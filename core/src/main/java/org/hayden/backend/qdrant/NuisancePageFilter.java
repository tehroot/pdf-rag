package org.hayden.backend.qdrant;

import jakarta.enterprise.context.ApplicationScoped;
import org.eclipse.microprofile.config.inject.ConfigProperty;

import java.awt.image.BufferedImage;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Classifies zero-value / boilerplate pages at ingest time so the text and visual
 * pipelines can skip embedding and indexing them without renumbering PDF pages.
 *
 * <p>Modes ({@code ingest.nuisance.filter-mode}):
 * <ul>
 *   <li>{@code off} — never skip pages.</li>
 *   <li>{@code blank_only} — skip visually blank pages (low interior ink fraction and
 *       minimal extracted text) and {@code "This page intentionally left blank"} pages.</li>
 *   <li>{@code blank_and_admin} — {@code blank_only} plus pure DTIC administrative
 *       boilerplate forms with no abstract or technical prose (Destruction Notice,
 *       Distribution List, DTIC Form 50 Accession For / Availability Codes, pure
 *       classification/distribution stamp sheets).</li>
 * </ul>
 *
 * <p>Always kept (never skipped by any mode): DD Form 1473 / SF 298 pages carrying an
 * abstract, title/cover pages, references/bibliography, table of contents, list of
 * figures/tables, acknowledgments, preface/foreword, and technical body pages.
 */
@ApplicationScoped
public class NuisancePageFilter {

    public enum Mode {
        OFF,
        BLANK_ONLY,
        BLANK_AND_ADMIN;

        public static Mode parse(String raw) {
            if (raw == null || raw.isBlank()) {
                return OFF;
            }
            return switch (raw.trim().toLowerCase(Locale.ROOT).replace('-', '_')) {
                case "off", "none", "false", "disabled" -> OFF;
                case "blank_only", "blank" -> BLANK_ONLY;
                case "blank_and_admin", "all" -> BLANK_AND_ADMIN;
                default -> throw new IllegalArgumentException(
                        "Unknown ingest.nuisance.filter-mode='" + raw
                                + "' (expected off | blank_only | blank_and_admin)");
            };
        }
    }

    public enum Reason {
        NONE,
        BLANK_IMAGE,
        INTENTIONALLY_BLANK,
        ADMIN_FORM;

        public boolean isNuisance() {
            return this != NONE;
        }
    }

    private static final Pattern ILB_PHRASE = Pattern.compile(
            "(?i)(?:this\\s+page\\s+(?:is\\s+|has\\s+been\\s+)?intentionally\\s+(?:left\\s+)?blank"
                    + "|intentionally\\s+(?:left\\s+)?blank"
                    + "|page\\s+intentionally\\s+blank)");

    private static final Pattern ILB_STRIP_BOILERPLATE = Pattern.compile(
            "(?i)(?:this\\s+page\\s+(?:is\\s+|has\\s+been\\s+)?intentionally\\s+(?:left\\s+)?blank"
                    + "|intentionally\\s+(?:left\\s+)?blank"
                    + "|page\\s+intentionally\\s+blank"
                    + "|unclassified|distribution\\s+unlimited|approved\\s+for\\s+public\\s+release"
                    + "|\\bpage\\s+[ivxlcdm\\d-]+\\b"
                    + "|\\b[ivxlcdm]+\\b"
                    + "|\\b\\d+\\b)");

    /** Sections we explicitly preserve even in {@code blank_and_admin} mode. */
    private static final Pattern KEEP_SECTIONS = Pattern.compile(
            "(?i)\\b(?:table\\s+of\\s+contents"
                    + "|list\\s+of\\s+(?:figures|tables|illustrations|symbols|abbreviations|acronyms)"
                    + "|acknowledg(?:e)?ments?"
                    + "|references|bibliography"
                    + "|preface|foreword|executive\\s+summary)\\b");

    private static final Pattern ABSTRACT_WORD = Pattern.compile("(?i)\\babstract\\b");

    /** High-specificity pure-admin form signatures (never technical prose). */
    private static final Pattern ADMIN_DESTROY = Pattern.compile(
            "(?i)(?:destroy\\s+this\\s+report|do\\s+not\\s+return\\s+it\\s+to\\s+the\\s+originator)");

    private static final Pattern ADMIN_ACCESSION = Pattern.compile("(?i)accession\\s+for");
    private static final Pattern ADMIN_ACCESSION_COMPANION = Pattern.compile(
            "(?i)(?:ntis\\s+gra|dtic\\s+tab|availability\\s+codes|avail\\s+and/or|unannounced)");

    private static final Pattern ADMIN_DIST_LIST = Pattern.compile("(?i)distribution\\s+list");
    private static final Pattern ADMIN_DIST_COMPANION = Pattern.compile(
            "(?i)(?:no\\.?\\s*of\\s+copies|\\bcopies\\b|\\battn\\b|cameron\\s+station|defense\\s+technical\\s+information\\s+center)");

    private static final Pattern ADMIN_BURDEN = Pattern.compile(
            "(?i)(?:public\\s+reporting\\s+burden|omb\\s+no\\.?\\s*0704)");

    private static final Pattern[] ADMIN_STAMP_MARKERS = {
            Pattern.compile("(?i)distribution\\s+statement"),
            Pattern.compile("(?i)approved\\s+for\\s+public\\s+release"),
            Pattern.compile("(?i)distribution\\s+unlimited"),
            Pattern.compile("(?i)security\\s+classification\\s+of\\s+this\\s+page"),
            Pattern.compile("(?i)this\\s+report\\s+has\\s+been\\s+reviewed"),
            Pattern.compile("(?i)downgrad(?:ed|ing)"),
            Pattern.compile("(?i)defense\\s+technical\\s+information\\s+center"),
            Pattern.compile("(?i)cameron\\s+station"),
            Pattern.compile("(?i)report\\s+documentation\\s+page"),
            Pattern.compile("(?i)dd\\s*form\\s*1473|standard\\s+form\\s+298|\\bsf\\s*298\\b"),
    };

    private static final int ILB_MAX_RESIDUAL_CHARS = 40;
    private static final int ADMIN_STAMP_MAX_CHARS = 800;
    private static final int ADMIN_PURE_MAX_CHARS = 1600;
    private static final int LUMA_DELTA_THRESHOLD = 25;

    @ConfigProperty(name = "ingest.nuisance.filter-mode", defaultValue = "blank_and_admin")
    String configuredMode = "blank_and_admin";

    @ConfigProperty(name = "ingest.nuisance.store-skipped-image", defaultValue = "true")
    boolean storeSkippedImage = true;

    @ConfigProperty(name = "ingest.nuisance.blank-max-ink-fraction", defaultValue = "0.0015")
    double blankMaxInkFraction = 0.0015;

    @ConfigProperty(name = "ingest.nuisance.blank-max-chars", defaultValue = "30")
    int blankMaxChars = 30;

    public Mode mode() {
        return Mode.parse(configuredMode);
    }

    public boolean enabled() {
        return mode() != Mode.OFF;
    }

    public boolean storeSkippedImage() {
        return storeSkippedImage;
    }

    /**
     * Classify a page from its extracted text alone (used by {@link ChunkPipeline}).
     */
    public Reason classifyText(String pageText) {
        Mode m = mode();
        if (m == Mode.OFF || pageText == null) {
            return Reason.NONE;
        }
        String trimmed = pageText.trim();
        if (trimmed.isEmpty()) {
            return Reason.NONE;
        }
        if (isIntentionallyBlank(trimmed)) {
            return Reason.INTENTIONALLY_BLANK;
        }
        if (m == Mode.BLANK_AND_ADMIN && isPureAdminForm(trimmed)) {
            return Reason.ADMIN_FORM;
        }
        return Reason.NONE;
    }

    /**
     * Classify a rendered page using both its pixel ink fraction and its extracted text
     * (used by {@link ColPaliPipeline}).
     */
    public Reason classifyPage(double inkFraction, String pageText) {
        Mode m = mode();
        if (m == Mode.OFF) {
            return Reason.NONE;
        }
        String trimmed = pageText == null ? "" : pageText.trim();
        int nonWs = countNonWhitespace(trimmed);
        if (inkFraction >= 0.0 && inkFraction < blankMaxInkFraction && nonWs < blankMaxChars) {
            return Reason.BLANK_IMAGE;
        }
        return classifyText(trimmed);
    }

    /**
     * Compute the fraction of interior pixels whose luminance differs from the page's
     * dominant background luminance by more than {@value #LUMA_DELTA_THRESHOLD}.
     *
     * <p>Ignores the outer 5% scan-border margin and subsamples at stride 4 so typical
     * 150-DPI pages evaluate in &lt;0.5 ms without allocating a copy. Handles both
     * white blank scans and dark/gray microfilm separator pages.
     */
    public static double computeInkFraction(BufferedImage image) {
        if (image == null) {
            return 1.0;
        }
        int w = image.getWidth();
        int h = image.getHeight();
        if (w <= 0 || h <= 0) {
            return 0.0;
        }
        int x0 = Math.max(0, w / 20);
        int x1 = Math.min(w, w - w / 20);
        int y0 = Math.max(0, h / 20);
        int y1 = Math.min(h, h - h / 20);
        if (x1 <= x0 || y1 <= y0) {
            x0 = 0; x1 = w; y0 = 0; y1 = h;
        }
        int step = Math.max(1, Math.min(4, Math.min(x1 - x0, y1 - y0)));

        int[] hist = new int[256];
        int total = 0;
        for (int y = y0; y < y1; y += step) {
            for (int x = x0; x < x1; x += step) {
                int rgb = image.getRGB(x, y);
                int luma = (((rgb >> 16) & 0xFF) * 77
                        + ((rgb >> 8) & 0xFF) * 150
                        + (rgb & 0xFF) * 29) >> 8;
                hist[luma]++;
                total++;
            }
        }
        if (total == 0) {
            return 0.0;
        }
        // Dominant background luminance = median of interior pixels.
        int half = total / 2;
        int acc = 0;
        int bgLuma = 255;
        for (int v = 0; v < 256; v++) {
            acc += hist[v];
            if (acc >= half) {
                bgLuma = v;
                break;
            }
        }
        int ink = 0;
        int lo = Math.max(0, bgLuma - LUMA_DELTA_THRESHOLD);
        int hi = Math.min(255, bgLuma + LUMA_DELTA_THRESHOLD);
        for (int v = 0; v < lo; v++) {
            ink += hist[v];
        }
        for (int v = hi + 1; v < 256; v++) {
            ink += hist[v];
        }
        return (double) ink / (double) total;
    }

    private static boolean isIntentionallyBlank(String text) {
        if (!ILB_PHRASE.matcher(text).find()) {
            return false;
        }
        String residual = ILB_STRIP_BOILERPLATE.matcher(text).replaceAll(" ");
        int letters = 0;
        for (int i = 0; i < residual.length(); i++) {
            if (Character.isLetterOrDigit(residual.charAt(i))) {
                letters++;
            }
        }
        return letters < ILB_MAX_RESIDUAL_CHARS;
    }

    private static boolean isPureAdminForm(String text) {
        // Always keep TOC, acknowledgments, references, preface, executive summary.
        if (KEEP_SECTIONS.matcher(text).find()) {
            return false;
        }
        // Always keep any page carrying an Abstract (e.g., DD Form 1473 / SF 298 with abstract).
        if (ABSTRACT_WORD.matcher(text).find()) {
            return false;
        }
        int len = text.length();

        // High-specificity administrative notices / DTIC Form 50 / distribution lists.
        if (len <= ADMIN_PURE_MAX_CHARS) {
            if (ADMIN_DESTROY.matcher(text).find()) {
                return true;
            }
            if (ADMIN_ACCESSION.matcher(text).find()
                    && ADMIN_ACCESSION_COMPANION.matcher(text).find()) {
                return true;
            }
            if (ADMIN_DIST_LIST.matcher(text).find()
                    && ADMIN_DIST_COMPANION.matcher(text).find()) {
                return true;
            }
            if (ADMIN_BURDEN.matcher(text).find() && len <= 1200) {
                return true;
            }
        }

        // Pure short classification / distribution stamp sheet or abstractless form boilerplate.
        if (len <= ADMIN_STAMP_MAX_CHARS) {
            int hits = 0;
            for (Pattern p : ADMIN_STAMP_MARKERS) {
                if (p.matcher(text).find()) {
                    hits++;
                    if (hits >= 2) {
                        return true;
                    }
                }
            }
        }
        return false;
    }

    private static int countNonWhitespace(String s) {
        int n = 0;
        for (int i = 0; i < s.length(); i++) {
            if (!Character.isWhitespace(s.charAt(i))) {
                n++;
            }
        }
        return n;
    }
}
