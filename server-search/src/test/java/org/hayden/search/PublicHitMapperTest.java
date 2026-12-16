package org.hayden.search;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.hayden.backend.qdrant.UuidV5;
import org.hayden.ingest.SearchHit;
import org.hayden.search.api.Hit;
import org.hayden.search.map.MapLookup;
import org.junit.jupiter.api.Test;

import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

/** Field allowlist (T3), L1 page, L2 map, accession, truncation. */
class PublicHitMapperTest {

    static final String DOC = "6f1c0c3e-1111-5222-8333-444455556666";
    static final Set<String> ALLOWED = Set.of("rank", "doc_id", "accession", "title", "page", "page_start",
            "page_end", "text", "score", "confidence", "page_image", "map");

    static SearchHit hit(String filename, int pageStart, int pageEnd, Integer page, String text,
                         Map<String, Object> meta) {
        return new SearchHit(0.03, text, "/host/tank/documents/archive-org-dtic/ingest/r/s1/" + filename,
                filename, DOC, 0, pageStart, pageEnd, 0.8, page == null ? null : 40.0, "high", meta, page);
    }

    @Test
    void output_hasOnlyAllowlistedFields_andNoHostPath() {
        SearchHit h = hit("DTIC_ADA459530.pdf", 3, 4, 4, "text",
                Map.of("source", "/host/tank/x", "batch", "s20260918T101010-0042", "title", "A  Title"));
        List<Hit> out = PublicHitMapper.map(List.of(h), null, true);

        JsonNode json = new ObjectMapper().valueToTree(out.get(0));
        Set<String> names = new TreeSet<>();
        for (Iterator<String> it = json.fieldNames(); it.hasNext(); ) names.add(it.next());
        assertThat(names).isEqualTo(new TreeSet<>(ALLOWED));
        String all = json.toString();
        assertThat(all).doesNotContain("/host").doesNotContain("tank").doesNotContain("s20260918T101010");
        assertThat(out.get(0).title()).isEqualTo("A Title");
        assertThat(out.get(0).accession()).isEqualTo("ADA459530");
    }

    @Test
    void l1_page_matchedElsePageStart() {
        List<Hit> out = PublicHitMapper.map(List.of(
                hit("a.pdf", 3, 4, 4, "t", Map.of()),
                hit("b.pdf", 7, 8, null, "t", Map.of())), null, true);
        assertThat(out.get(0).page()).isEqualTo(4);
        assertThat(out.get(0).pageImage()).isEqualTo(new Hit.PageRef(DOC, 4));
        assertThat(out.get(1).page()).isEqualTo(7);
        assertThat(out.get(0).rank()).isEqualTo(1);
        assertThat(out.get(1).rank()).isEqualTo(2);
    }

    @Test
    void textHitWithNoPageMatch_onAVisualKb_getsPageImageAtPageStart() {
        // No page hit matched (page == null) and no map loaded: the KB flag decides.
        Hit out = PublicHitMapper.map(List.of(hit("b.pdf", 7, 8, null, "t", Map.of())), null, true).get(0);
        assertThat(out.pageImage()).isEqualTo(new Hit.PageRef(DOC, 7));
        assertThat(out.map()).isNull();
    }

    @Test
    void kbWithoutVisualIndex_hasNoPageImage_evenForAMatchedPage() {
        Hit out = PublicHitMapper.map(List.of(hit("a.pdf", 3, 4, 4, "t", Map.of())), null, false).get(0);
        assertThat(out.pageImage()).isNull();
        assertThat(out.page()).isEqualTo(4);
    }

    @Test
    void l2_mapFromTheLookup_orNull() {
        MapLookup m = MapLookup.parse(LookupFixtureWriter.write("g1", List.of(
                new LookupFixtureWriter.Entry(UUID.fromString(UuidV5.forPage(DOC, 7)), 0.25, 0.5, 42))), "g1");
        List<Hit> out = PublicHitMapper.map(List.of(
                hit("a.pdf", 3, 4, 4, "t", Map.of()),
                hit("b.pdf", 7, 7, null, "t", Map.of())), m, false);
        assertThat(out.get(0).map()).isNull();
        assertThat(out.get(1).map().x()).isCloseTo(0.25, within(1.0 / 65535));
        assertThat(out.get(1).map().topic()).isEqualTo(42);
        assertThat(out.get(1).pageImage()).as("page_image is not tied to the map").isNull();
    }

    @Test
    void accession_variants() {
        assertThat(PublicHitMapper.accession("DTIC_ADA459530.pdf")).isEqualTo("ADA459530");
        assertThat(PublicHitMapper.accession("dtic_ada459530.PDF")).isEqualTo("ADA459530");
        assertThat(PublicHitMapper.accession("ADB123456.pdf")).isEqualTo("ADB123456");
        assertThat(PublicHitMapper.accession("report final.pdf")).isNull();
        assertThat(PublicHitMapper.accession(null)).isNull();
    }

    @Test
    void text_isTruncatedTo700CodePoints_andBadDocIdIsDropped() {
        String longText = "😀".repeat(800);
        Hit out = PublicHitMapper.map(List.of(hit("a.pdf", 1, 1, null, longText, Map.of())), null, true).get(0);
        assertThat(out.text().codePointCount(0, out.text().length())).isEqualTo(700);

        SearchHit bad = new SearchHit(1, "t", "s", "f", "../../etc", 0, Map.of());
        assertThat(PublicHitMapper.map(List.of(bad), null, true)).isEmpty();
    }

    @Test
    void warnings_becomeFixedCodes() {
        assertThat(PublicHitMapper.warningCodes(List.of(
                "ColPali sidecar unreachable mid-search; degraded to text_only. I/O error calling http://10.40.0.167:8090",
                "retrieval_mode=fusion requested but KB has no visual index; falling back to text_only",
                "something new")))
                .containsExactly("visual_unavailable", "no_visual_index");
    }

    @Test
    void warningCodes_splitFallback_mapsToItsOwnCode() {
        assertThat(PublicHitMapper.warningCodes(List.of(
                org.hayden.backend.qdrant.ColPaliPipeline.SPLIT_FALLBACK_WARNING)))
                .containsExactly("visual_split_fallback");
    }
}
