package org.hayden.search;

import org.hayden.backend.qdrant.UuidV5;
import org.hayden.ingest.SearchHit;
import org.hayden.search.api.Hit;
import org.hayden.search.map.MapLookup;
import org.jboss.logging.Logger;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Pattern;

/**
 * Internal hits → public hits (public-search v1 §3.2; corpus map L1, L2). An
 * allowlist: only the contract fields go out. Never source, filename,
 * metadata, or any other payload key.
 */
public final class PublicHitMapper {

    private static final Logger LOG = Logger.getLogger(PublicHitMapper.class);

    public static final int TEXT_MAX_CHARS = 700;
    public static final int TITLE_MAX_CHARS = 300;
    private static final Pattern ACCESSION = Pattern.compile("^[A-Z]{2,4}[0-9]{4,8}$");
    private static final Set<String> CONFIDENCE = Set.of("high", "medium", "low");

    private PublicHitMapper() {
    }

    /**
     * @param lookup      the live map, or null (every {@code map} is then null)
     * @param visualIndex the KB has a visual index ({@code <kb>_pages} exists).
     *                    Then every hit gets {@code page_image} = (doc_id, page),
     *                    also a text hit with no page match (page = page_start).
     *                    Not tied to the map: pages ingested after a map build
     *                    keep their image. A missing file is the page route's 404.
     */
    public static List<Hit> map(List<SearchHit> hits, MapLookup lookup, boolean visualIndex) {
        List<Hit> out = new ArrayList<>(hits.size());
        for (SearchHit h : hits) {
            if (h.docId() == null || !RequestLimits.UUID_ANY.matcher(h.docId()).matches()) {
                LOG.warnf("hit dropped: doc_id is not a UUID");
                continue;
            }
            int page = Math.max(1, h.effectivePage());                       // L1
            MapLookup.Point p = lookup == null ? null
                    : lookup.find(UUID.fromString(UuidV5.forPage(h.docId(), page)));
            int pageStart = Math.max(1, h.pageStart());
            out.add(new Hit(
                    out.size() + 1,
                    h.docId(),
                    accession(h.filename()),
                    title(h.metadata() == null ? null : h.metadata().get("title")),
                    page,
                    pageStart,
                    Math.max(pageStart, h.pageEnd()),
                    truncate(h.text(), TEXT_MAX_CHARS),
                    finite(h.score()),
                    h.confidence() != null && CONFIDENCE.contains(h.confidence()) ? h.confidence() : null,
                    visualIndex ? new Hit.PageRef(h.docId(), page) : null,
                    p == null ? null : new Hit.MapPoint(p.x(), p.y(), p.topic())));     // L2
        }
        return out;
    }

    /** DTIC accession from the file name ({@code DTIC_ADA459530.pdf} → {@code ADA459530}), else null. */
    public static String accession(String filename) {
        if (filename == null) return null;
        String n = filename;
        int slash = Math.max(n.lastIndexOf('/'), n.lastIndexOf('\\'));
        if (slash >= 0) n = n.substring(slash + 1);
        n = n.toUpperCase(Locale.ROOT);
        if (n.endsWith(".PDF")) n = n.substring(0, n.length() - 4);
        if (n.startsWith("DTIC_")) n = n.substring(5);
        return ACCESSION.matcher(n).matches() ? n : null;
    }

    static String title(Object v) {
        if (!(v instanceof String s)) return null;
        String t = RequestLimits.normalizeQuery(s);
        return t.isEmpty() ? null : truncate(t, TITLE_MAX_CHARS);
    }

    /** At most {@code max} code points (JSON Schema maxLength counts code points). */
    static String truncate(String s, int max) {
        if (s == null) return null;
        if (s.codePointCount(0, s.length()) <= max) return s;
        return s.substring(0, s.offsetByCodePoints(0, max));
    }

    private static double finite(double v) {
        return Double.isFinite(v) ? v : 0.0;
    }

    /** Internal warning texts → fixed public codes; unknown texts are dropped. */
    public static List<String> warningCodes(List<String> warnings) {
        List<String> out = new ArrayList<>();
        if (warnings == null) return out;
        for (String w : warnings) {
            String l = w == null ? "" : w.toLowerCase(Locale.ROOT);
            // The split fallback first: its fixed text (ColPaliPipeline.SPLIT_FALLBACK_WARNING)
            // has no "sidecar", but keep the order explicit.
            String code = l.contains("split query fell back") ? "visual_split_fallback"
                    : l.contains("sidecar") ? "visual_unavailable"
                    : l.contains("no visual index") ? "no_visual_index" : null;
            if (code == null) {
                LOG.warnf("search warning not mapped to a public code: %s", w);
            } else if (!out.contains(code)) {
                out.add(code);
            }
        }
        return out;
    }
}
