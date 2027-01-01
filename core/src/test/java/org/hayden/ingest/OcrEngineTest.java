package org.hayden.ingest;

import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.util.List;
import java.util.Set;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;

class OcrEngineTest {

    private static final String RUS_PAGE = "Станция наведения ракет измеряет дальность и скорость цели радиолокатором";
    private static final String ENG_PAGE = "The guidance radar measures range and velocity of the target accurately";
    private static final String MIXED_DIAGRAM_PAGE = "Станция R1 R2 C1 L1 MHz dB kHz cos sin сигнал";

    @Test
    void planLanguages_russianManualWithOneMixedDiagramPage_doesNotDoubleOcrAllPages() throws Exception {
        OcrEngine ocr = engineWithRusInstalled();
        List<Integer> pages = IntStream.rangeClosed(1, 40).boxed().toList();
        AtomicInteger calls = new AtomicInteger();

        OcrEngine.LangPlan plan = ocr.planLanguages(pages, page -> {
            calls.incrementAndGet();
            // Simulate one schematic/formula page landing in the 12-page sample (k=6 -> index 21 -> page 22)
            return page == 22 ? MIXED_DIAGRAM_PAGE : RUS_PAGE;
        });

        assertThat(plan.label()).isEqualTo("rus");
        assertThat(plan.perPage()).isEmpty();
        assertThat(calls.get()).isEqualTo(12);
    }

    @Test
    void planLanguages_englishDocWithOneNoisyMixedPage_doesNotDoubleOcrAllPages() throws Exception {
        OcrEngine ocr = engineWithRusInstalled();
        List<Integer> pages = IntStream.rangeClosed(1, 40).boxed().toList();
        AtomicInteger calls = new AtomicInteger();

        OcrEngine.LangPlan plan = ocr.planLanguages(pages, page -> {
            calls.incrementAndGet();
            return page == 22 ? MIXED_DIAGRAM_PAGE : ENG_PAGE;
        });

        assertThat(plan.label()).isEqualTo("eng");
        assertThat(plan.perPage()).isEmpty();
        assertThat(calls.get()).isEqualTo(12);
    }

    @Test
    void planLanguages_dualLanguageDocWithBothPureAlphabets_classifiesPerPage() throws Exception {
        OcrEngine ocr = engineWithRusInstalled();
        List<Integer> pages = IntStream.rangeClosed(1, 20).boxed().toList();
        AtomicInteger calls = new AtomicInteger();

        OcrEngine.LangPlan plan = ocr.planLanguages(pages, page -> {
            calls.incrementAndGet();
            return page <= 10 ? ENG_PAGE : RUS_PAGE;
        });

        assertThat(plan.label()).isEqualTo("rus+eng");
        assertThat(calls.get()).isEqualTo(20);
        assertThat(plan.forPage(1)).isEqualTo("eng");
        assertThat(plan.forPage(20)).isEqualTo("rus");
    }

    private static OcrEngine engineWithRusInstalled() throws Exception {
        OcrEngine ocr = new OcrEngine();
        ocr.lang = OcrEngine.AUTO;
        ocr.threads = 2;
        Field installed = OcrEngine.class.getDeclaredField("installed");
        installed.setAccessible(true);
        installed.set(ocr, Set.of("eng", "rus", "osd"));
        return ocr;
    }
}
