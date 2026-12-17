package org.hayden.search.bulk;

import org.hayden.backend.qdrant.FilesystemPageImageStore;
import org.hayden.search.PageScale;

import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Bulk page-copy renderer for the S3 page cache (docs/plans/page-cache-bulk-v1.md, step B1).
 * A plain main class (no Quarkus, no network): it runs from the server-search image, so the
 * copies come from the same {@link PageScale} code and the same JDK as the live page route,
 * byte for byte.
 *
 * <pre>
 * java -cp '/app/app/*:/app/lib/main/*' org.hayden.search.bulk.PageBulk
 *     --root /pages --kb dtic_archive --width 256 --manifest /work/manifest.tsv
 *     --spool /work/spool [--skip /work/existing.tsv]... [--limit N]
 *     [--spool-max-files 10000] [--dry-run] [--verify-dir /work/ref]
 * </pre>
 *
 * <ul>
 * <li>manifest: lines {@code doc_id<TAB>page}; '#' lines and blank lines are ignored.</li>
 * <li>skip files: one key per line in the first tab-separated column, as the S3 key
 *     {@code pages/<doc>/<page>/<w>.png} (the existing-keys listing and the uploader's
 *     checkpoint have that form). Keys of another width are ignored.</li>
 * <li>spool: each copy is written as {@code <doc>.<page>.<w>.png.part}, then renamed to
 *     {@code <doc>.<page>.<w>.png} (the uploader takes only complete names). A copy that is
 *     already in the spool is not made again (resume after a stop).</li>
 * <li>flow control: while {@code spool/PAUSE} exists the job waits (the uploader writes it
 *     from its pause rules and its time window); {@code spool/STOP} ends the job after the
 *     current page; above {@code --spool-max-files} copies in the spool the job waits.</li>
 * <li>at the end of a complete run (not after STOP) the job writes {@code spool/DONE} with
 *     the summary; the uploader ends when DONE exists and the spool holds no copy.</li>
 * <li>missing source pages go to {@code spool/missing.tsv}; unreadable ones to
 *     {@code spool/failed.tsv}. Neither stops the job.</li>
 * <li>{@code --dry-run}: make the copies, write nothing; print the size and time
 *     distribution. {@code --verify-dir}: for each manifest page, compare the SHA-256 of the
 *     copy with {@code <dir>/<doc>-<page>.png} (reference copies downloaded from S3); exit 1 on
 *     any difference.</li>
 * </ul>
 * Summary: one JSON line on stdout at the end; progress lines on stderr.
 */
public final class PageBulk {

    static final Pattern UUID = Pattern.compile(
            "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$");
    static final Set<Integer> WIDTHS = Set.of(256, 512, 1024);
    static final String PAUSE = "PAUSE", STOP = "STOP", DONE = "DONE";
    static final int COUNT_EVERY = 200;

    /** Parsed command line. */
    record Options(Path root, String kb, int width, Path manifest, Path spool, List<Path> skip, long limit,
                   int spoolMaxFiles, boolean dryRun, Path verifyDir, long pollMs) {
    }

    /** One manifest entry. */
    record Page(String doc, int page) {
        String s3Key(int w) {
            return "pages/" + doc + "/" + page + "/" + w + ".png";
        }

        String spoolName(int w) {
            return doc + "." + page + "." + w + ".png";
        }
    }

    /** Counters of one run (also the JSON summary). */
    static final class Stats {
        long made, skipped, inSpool, missing, failed, bytes, verified, verifyDiff;
        final List<Double> ms = new ArrayList<>();
        final List<Integer> sizes = new ArrayList<>();
        boolean stopped;

        String json() {
            return String.format(Locale.ROOT,
                    "{\"made\":%d,\"skipped\":%d,\"in_spool\":%d,\"missing\":%d,\"failed\":%d,\"bytes\":%d,"
                            + "\"size_p50\":%d,\"size_p90\":%d,\"ms_p50\":%.1f,\"ms_p90\":%.1f,"
                            + "\"verified\":%d,\"verify_diff\":%d,\"stopped\":%s}",
                    made, skipped, inSpool, missing, failed, bytes, pct(sizes, 0.5), pct(sizes, 0.9),
                    pctD(ms, 0.5), pctD(ms, 0.9), verified, verifyDiff, stopped);
        }

        static int pct(List<Integer> xs, double f) {
            if (xs.isEmpty()) return 0;
            List<Integer> s = new ArrayList<>(xs);
            s.sort(null);
            return s.get(Math.min(s.size() - 1, (int) (f * s.size())));
        }

        static double pctD(List<Double> xs, double f) {
            if (xs.isEmpty()) return 0;
            List<Double> s = new ArrayList<>(xs);
            s.sort(null);
            return s.get(Math.min(s.size() - 1, (int) (f * s.size())));
        }
    }

    private PageBulk() {
    }

    public static void main(String[] args) throws Exception {
        Options o;
        try {
            o = parse(args);
        } catch (IllegalArgumentException e) {
            System.err.println("PageBulk: " + e.getMessage());
            System.exit(2);
            return;
        }
        Stats st = run(o, System.err);
        System.out.println(st.json());
        System.exit(o.verifyDir() != null && st.verifyDiff > 0 ? 1 : 0);
    }

    static Options parse(String[] a) {
        Path root = null, manifest = null, spool = null, verify = null;
        String kb = null;
        int width = 256, maxFiles = 10_000;
        long limit = Long.MAX_VALUE, poll = 5_000;
        boolean dry = false;
        List<Path> skip = new ArrayList<>();
        for (int i = 0; i < a.length; i++) {
            String k = a[i];
            switch (k) {
                case "--dry-run" -> dry = true;
                case "--root" -> root = Path.of(val(a, ++i, k));
                case "--kb" -> kb = val(a, ++i, k);
                case "--width" -> width = Integer.parseInt(val(a, ++i, k));
                case "--manifest" -> manifest = Path.of(val(a, ++i, k));
                case "--spool" -> spool = Path.of(val(a, ++i, k));
                case "--skip" -> skip.add(Path.of(val(a, ++i, k)));
                case "--limit" -> limit = Long.parseLong(val(a, ++i, k));
                case "--spool-max-files" -> maxFiles = Integer.parseInt(val(a, ++i, k));
                case "--verify-dir" -> verify = Path.of(val(a, ++i, k));
                case "--poll-ms" -> poll = Long.parseLong(val(a, ++i, k));
                default -> throw new IllegalArgumentException("unknown option " + k);
            }
        }
        if (root == null || kb == null || manifest == null) {
            throw new IllegalArgumentException("--root, --kb and --manifest are required");
        }
        if (!WIDTHS.contains(width)) throw new IllegalArgumentException("--width must be 256, 512 or 1024");
        if (spool == null && !dry && verify == null) {
            throw new IllegalArgumentException("--spool is required unless --dry-run or --verify-dir");
        }
        if (limit < 1 || maxFiles < 1 || poll < 1) throw new IllegalArgumentException("limits must be >= 1");
        return new Options(root, kb, width, manifest, spool, List.copyOf(skip), limit, maxFiles, dry, verify, poll);
    }

    private static String val(String[] a, int i, String k) {
        if (i >= a.length) throw new IllegalArgumentException(k + " needs a value");
        return a[i];
    }

    static List<Page> readManifest(Path p) throws IOException {
        List<Page> out = new ArrayList<>();
        int n = 0;
        for (String line : Files.readAllLines(p, StandardCharsets.UTF_8)) {
            n++;
            String t = line.strip();
            if (t.isEmpty() || t.startsWith("#")) continue;
            String[] f = t.split("\t");
            if (f.length < 2 || !UUID.matcher(f[0]).matches()) {
                throw new IllegalArgumentException("manifest line " + n + ": expected doc_id<TAB>page");
            }
            int page = Integer.parseInt(f[1].strip());
            if (page < 1) throw new IllegalArgumentException("manifest line " + n + ": page < 1");
            out.add(new Page(f[0].toLowerCase(Locale.ROOT), page));
        }
        return out;
    }

    /** S3 keys of this width from the skip files (first tab-separated column). */
    static Set<String> readSkip(List<Path> files, int w) throws IOException {
        Set<String> keys = new HashSet<>();
        String suffix = "/" + w + ".png";
        for (Path f : files) {
            for (String line : Files.readAllLines(f, StandardCharsets.UTF_8)) {
                String k = line.split("\t", 2)[0].strip();
                if (k.startsWith("pages/") && k.endsWith(suffix)) keys.add(k);
            }
        }
        return keys;
    }

    static Stats run(Options o, PrintStream log) throws IOException, InterruptedException {
        List<Page> pages = readManifest(o.manifest());
        Set<String> skip = readSkip(o.skip(), o.width());
        boolean write = !o.dryRun() && o.verifyDir() == null;
        if (write) Files.createDirectories(o.spool());
        Path root = o.root().toAbsolutePath().normalize();
        Stats st = new Stats();
        long t0 = System.nanoTime(), lastLog = t0;
        int sinceCount = COUNT_EVERY;   // count the spool before the first copy
        for (Page p : pages) {
            if (st.made >= o.limit()) break;
            if (skip.contains(p.s3Key(o.width()))) {
                st.skipped++;
                continue;
            }
            if (write) {
                if (Files.exists(o.spool().resolve(p.spoolName(o.width())))) {
                    st.inSpool++;
                    continue;
                }
                boolean count = sinceCount >= COUNT_EVERY;
                if (waitWhilePausedOrFull(o, st, count)) break;
                if (count) sinceCount = 0;
            }
            Path src = root.resolve(FilesystemPageImageStore.keyFor(o.kb(), p.doc(), p.page())).normalize();
            if (!src.startsWith(root)) throw new IllegalStateException("path outside the root: " + src);
            byte[] in;
            try {
                in = Files.readAllBytes(src);
            } catch (NoSuchFileException e) {
                st.missing++;
                if (write) append(o.spool().resolve("missing.tsv"), p.doc() + "\t" + p.page());
                continue;
            }
            long t = System.nanoTime();
            byte[] out;
            try {
                out = PageScale.scaleToWidth(in, o.width());
            } catch (IOException | RuntimeException e) {
                st.failed++;
                if (write) append(o.spool().resolve("failed.tsv"), p.doc() + "\t" + p.page() + "\t" + e);
                continue;
            }
            st.ms.add((System.nanoTime() - t) / 1e6);
            st.sizes.add(out.length);
            st.bytes += out.length;
            st.made++;
            if (o.verifyDir() != null) {
                Path ref = o.verifyDir().resolve(p.doc() + "-" + p.page() + ".png");
                if (Files.exists(ref)) {
                    st.verified++;
                    if (!PageScale.sha256Hex(Files.readAllBytes(ref)).equals(PageScale.sha256Hex(out))) {
                        st.verifyDiff++;
                        log.println("verify: differs " + p.doc() + " " + p.page());
                    }
                }
            }
            if (write) {
                Path part = o.spool().resolve(p.spoolName(o.width()) + ".part");
                Files.write(part, out);
                Files.move(part, o.spool().resolve(p.spoolName(o.width())), StandardCopyOption.ATOMIC_MOVE);
                sinceCount++;
            }
            long now = System.nanoTime();
            if (now - lastLog > 60_000_000_000L) {
                lastLog = now;
                log.printf(Locale.ROOT, "PageBulk: made %d skipped %d in_spool %d missing %d failed %d, %.1f pages/s%n",
                        st.made, st.skipped, st.inSpool, st.missing, st.failed, st.made / ((now - t0) / 1e9));
            }
        }
        if (write && !st.stopped) {
            // The uploader ends when DONE exists and the spool holds no copy.
            Files.writeString(o.spool().resolve(DONE), st.json() + "\n", StandardCharsets.UTF_8);
        }
        return st;
    }

    /**
     * Waits while spool/PAUSE exists, and (when {@code count}) while the spool holds
     * {@code --spool-max-files} copies or more. Returns true when spool/STOP exists: the
     * caller ends the run. The caller asks for a count every {@link #COUNT_EVERY} copies.
     */
    static boolean waitWhilePausedOrFull(Options o, Stats st, boolean count) throws IOException, InterruptedException {
        while (true) {
            if (Files.exists(o.spool().resolve(STOP))) {
                st.stopped = true;
                return true;
            }
            if (Files.exists(o.spool().resolve(PAUSE))) {
                Thread.sleep(o.pollMs());
                continue;
            }
            if (!count) return false;
            if (countCopies(o.spool()) < o.spoolMaxFiles()) return false;
            Thread.sleep(o.pollMs());
        }
    }

    static int countCopies(Path spool) throws IOException {
        int n = 0;
        try (DirectoryStream<Path> ds = Files.newDirectoryStream(spool, "*.png")) {
            for (Path ignored : ds) n++;
        }
        return n;
    }

    private static void append(Path f, String line) throws IOException {
        Files.writeString(f, line + "\n", StandardCharsets.UTF_8,
                java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
    }
}
