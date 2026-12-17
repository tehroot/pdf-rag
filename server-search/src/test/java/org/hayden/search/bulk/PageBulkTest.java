package org.hayden.search.bulk;

import org.hayden.search.PageScale;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.Graphics2D;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** PageBulk: the manifest, the skip lists, the spool protocol, dry run and verify. */
class PageBulkTest {

    static final String D1 = "4e066489-2c76-5da9-af8d-f97b13561463";
    static final String D2 = "795876e5-1aae-573d-b0c1-7af9b28d8cae";
    static final PrintStream QUIET = new PrintStream(OutputStream.nullOutputStream());

    @TempDir
    Path tmp;
    Path root, spool, manifest;

    static byte[] pagePng(int w, int h, int seed) throws IOException {
        BufferedImage img = new BufferedImage(w, h, BufferedImage.TYPE_INT_RGB);
        Graphics2D g = img.createGraphics();
        g.setColor(Color.WHITE);
        g.fillRect(0, 0, w, h);
        g.setColor(new Color(seed * 40 % 255, 30, 60));
        for (int y = 30; y < h - 30; y += 17) g.fillRect(30, y, (w - 60) * ((y + seed) % 4 + 2) / 6, 6);
        g.dispose();
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        ImageIO.write(img, "png", bos);
        return bos.toByteArray();
    }

    void store(String doc, int page, byte[] png) throws IOException {
        Path f = root.resolve("dtic_archive").resolve(doc).resolve(String.format("%06d.png", page));
        Files.createDirectories(f.getParent());
        Files.write(f, png);
    }

    @BeforeEach
    void setUp() throws IOException {
        root = tmp.resolve("pages");
        spool = tmp.resolve("spool");
        manifest = tmp.resolve("manifest.tsv");
        store(D1, 1, pagePng(600, 780, 1));
        store(D1, 2, pagePng(600, 780, 2));
        store(D2, 1, pagePng(640, 800, 3));
        store(D2, 2, pagePng(200, 260, 4));     // already narrower than 256: stored bytes as they are
        Files.writeString(manifest, "# doc\tpage\n" + D1 + "\t1\n" + D1 + "\t2\n\n" + D2 + "\t1\n"
                + D2 + "\t2\n" + D2 + "\t3\n");  // D2 page 3 is missing
    }

    PageBulk.Options opts(String... extra) {
        List<String> a = new ArrayList<>(List.of("--root", root.toString(), "--kb", "dtic_archive",
                "--manifest", manifest.toString(), "--poll-ms", "10"));
        a.addAll(List.of(extra));
        return PageBulk.parse(a.toArray(String[]::new));
    }

    @Test
    void run_writesCompleteCopies_andRecordsMissing() throws Exception {
        PageBulk.Stats st = PageBulk.run(opts("--spool", spool.toString()), QUIET);
        assertThat(st.made).isEqualTo(4);
        assertThat(st.missing).isEqualTo(1);
        assertThat(Files.readString(spool.resolve("missing.tsv"))).isEqualTo(D2 + "\t3\n");
        Path copy = spool.resolve(D1 + ".1.256.png");
        byte[] src = Files.readAllBytes(root.resolve("dtic_archive/" + D1 + "/000001.png"));
        assertThat(Files.readAllBytes(copy)).isEqualTo(PageScale.scaleToWidth(src, 256));
        assertThat(Files.readAllBytes(spool.resolve(D2 + ".2.256.png")))
                .isEqualTo(Files.readAllBytes(root.resolve("dtic_archive/" + D2 + "/000002.png")));
        try (var s = Files.list(spool)) {
            assertThat(s.map(p -> p.getFileName().toString())).noneMatch(n -> n.endsWith(".part"));
        }
        assertThat(Files.readString(spool.resolve("DONE"))).contains("\"made\":4");
    }

    @Test
    void skipFiles_andTheSpool_preventRework() throws Exception {
        Path existing = tmp.resolve("existing.tsv");
        Files.writeString(existing, "pages/" + D1 + "/1/256.png\t36000\n"
                + "pages/" + D1 + "/2/512.png\t1\n"            // another width: ignored
                + "not-a-key\n");
        Path checkpoint = tmp.resolve("checkpoint.tsv");
        Files.writeString(checkpoint, "pages/" + D2 + "/1/256.png\tv1\tabc\t100\n");
        Files.createDirectories(spool);
        Files.write(spool.resolve(D1 + ".2.256.png"), new byte[]{1});
        PageBulk.Stats st = PageBulk.run(opts("--spool", spool.toString(), "--skip", existing.toString(),
                "--skip", checkpoint.toString()), QUIET);
        assertThat(st.skipped).isEqualTo(2);
        assertThat(st.inSpool).isEqualTo(1);
        assertThat(st.made).isEqualTo(1);                    // only D2 page 2
        assertThat(Files.readAllBytes(spool.resolve(D1 + ".2.256.png"))).containsExactly(1);
    }

    @Test
    void limit_stopsAfterNCopies() throws Exception {
        assertThat(PageBulk.run(opts("--spool", spool.toString(), "--limit", "2"), QUIET).made).isEqualTo(2);
    }

    @Test
    void stopFile_endsTheRun_beforeAnyCopy() throws Exception {
        Files.createDirectories(spool);
        Files.createFile(spool.resolve("STOP"));
        PageBulk.Stats st = PageBulk.run(opts("--spool", spool.toString()), QUIET);
        assertThat(st.stopped).isTrue();
        assertThat(st.made).isZero();
        assertThat(Files.exists(spool.resolve("DONE"))).isFalse();
    }

    @Test
    void pauseFile_holdsTheRun_untilRemoved() throws Exception {
        Files.createDirectories(spool);
        Path pause = Files.createFile(spool.resolve("PAUSE"));
        CompletableFuture<PageBulk.Stats> f = CompletableFuture.supplyAsync(() -> {
            try {
                return PageBulk.run(opts("--spool", spool.toString()), QUIET);
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        });
        Thread.sleep(200);
        assertThat(f).isNotDone();
        assertThat(PageBulk.countCopies(spool)).isZero();
        Files.delete(pause);
        assertThat(f.get(10, TimeUnit.SECONDS).made).isEqualTo(4);
    }

    @Test
    void fullSpool_waits_untilTheUploaderTakesCopies() throws Exception {
        Files.createDirectories(spool);
        Path other = Files.write(spool.resolve("x.1.256.png"), new byte[]{1});
        CompletableFuture<PageBulk.Stats> f = CompletableFuture.supplyAsync(() -> {
            try {
                return PageBulk.run(opts("--spool", spool.toString(), "--spool-max-files", "1"), QUIET);
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        });
        Thread.sleep(200);
        assertThat(f).isNotDone();
        Files.delete(other);                                  // the uploader took it
        assertThat(f.get(10, TimeUnit.SECONDS).made).isEqualTo(4);
    }

    @Test
    void dryRun_writesNothing() throws Exception {
        PageBulk.Stats st = PageBulk.run(opts("--dry-run"), QUIET);
        assertThat(st.made).isEqualTo(4);
        assertThat(st.sizes).hasSize(4);
        assertThat(Files.exists(spool)).isFalse();
        assertThat(st.json()).contains("\"made\":4").contains("\"missing\":1");
    }

    @Test
    void verify_countsMatches_andDifferences() throws Exception {
        Path ref = Files.createDirectories(tmp.resolve("ref"));
        byte[] src = Files.readAllBytes(root.resolve("dtic_archive/" + D1 + "/000001.png"));
        Files.write(ref.resolve(D1 + "-1.png"), PageScale.scaleToWidth(src, 256));
        Files.write(ref.resolve(D1 + "-2.png"), new byte[]{9, 9});
        PageBulk.Stats st = PageBulk.run(opts("--verify-dir", ref.toString()), QUIET);
        assertThat(st.verified).isEqualTo(2);
        assertThat(st.verifyDiff).isEqualTo(1);
        assertThat(Files.exists(spool)).isFalse();
    }

    @Test
    void parse_rejectsBadInput() throws IOException {
        assertThatThrownBy(() -> PageBulk.parse(new String[]{"--kb", "x"})).hasMessageContaining("required");
        assertThatThrownBy(() -> opts("--spool", "s", "--width", "300")).hasMessageContaining("--width");
        assertThatThrownBy(() -> opts("--bogus")).hasMessageContaining("unknown option");
        assertThatThrownBy(() -> opts()).hasMessageContaining("--spool is required");
        Files.writeString(manifest, "../../etc\t1\n");
        assertThatThrownBy(() -> PageBulk.readManifest(manifest)).hasMessageContaining("manifest line 1");
        Files.writeString(manifest, D1 + "\t0\n");
        assertThatThrownBy(() -> PageBulk.readManifest(manifest)).hasMessageContaining("page < 1");
    }
}
