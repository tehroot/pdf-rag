package org.hayden.backend.qdrant;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.enterprise.inject.Typed;
import org.eclipse.microprofile.config.inject.ConfigProperty;

import java.util.Arrays;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * Pure-Java client-side BM25 encoder paired with Qdrant's server-side IDF
 * modifier ({@code modifier: "idf"}).
 *
 * <p>Tokenization: lowercase ({@link Locale#ROOT}), split on
 * {@code [^\p{L}\p{N}]+}, drop tokens shorter than {@code minTermLength}.
 * No stopword list (Qdrant's live IDF handles frequent terms).
 *
 * <p>Term ID: {@code token.hashCode() & 0x7fffffff} (31-bit non-negative int,
 * deterministic across JVMs; rare hash collisions sum term frequencies before
 * BM25 saturation). Document weight is the BM25 saturated TF:
 * {@code f * (k1 + 1) / (f + k1 * (1 - b + b * docLen / avgLen))}.
 * Query weight is {@code 1.0f} per distinct term ID.
 *
 * <p>Typed strictly as {@link Bm25SparseEncoder} so {@link SparseEncoderProducer}
 * is the sole CDI producer of {@link SparseEncoder}.
 */
@ApplicationScoped
@Typed(Bm25SparseEncoder.class)
public class Bm25SparseEncoder implements SparseEncoder {

    private static final Pattern SPLIT = Pattern.compile("[^\\p{L}\\p{N}]+");

    @ConfigProperty(name = "ingest.sparse.enabled", defaultValue = "false")
    boolean enabled;

    @ConfigProperty(name = "ingest.sparse.vector-name", defaultValue = "text_bm25")
    String vectorName;

    @ConfigProperty(name = "ingest.sparse.bm25.k1", defaultValue = "1.5")
    double k1;

    @ConfigProperty(name = "ingest.sparse.bm25.b", defaultValue = "0.75")
    double b;

    /**
     * Expected average token length per chunk (default 90, empirically measured
     * on 116,137 sampled chunks of {@code dtic_archive}: mean 86.1, p50 89).
     */
    @ConfigProperty(name = "ingest.sparse.bm25.avg-len", defaultValue = "90.0")
    double avgLen;

    @ConfigProperty(name = "ingest.sparse.bm25.min-term-length", defaultValue = "2")
    int minTermLength;

    public Bm25SparseEncoder() {
    }

    /** Direct constructor for unit tests and non-CDI callers. */
    public Bm25SparseEncoder(boolean enabled, String vectorName,
                             double k1, double b, double avgLen, int minTermLength) {
        this.enabled = enabled;
        this.vectorName = vectorName;
        this.k1 = k1;
        this.b = b;
        this.avgLen = avgLen;
        this.minTermLength = minTermLength;
    }

    @Override
    public SparseVector encodeDocument(String text) {
        if (text == null || text.isBlank()) {
            return SparseVector.empty();
        }
        String[] parts = SPLIT.split(text.toLowerCase(Locale.ROOT));
        Map<Integer, Integer> freqs = new HashMap<>();
        int docLen = 0;
        for (String tok : parts) {
            if (tok.length() < minTermLength) {
                continue;
            }
            docLen++;
            int id = termId(tok);
            freqs.merge(id, 1, Integer::sum);
        }
        if (freqs.isEmpty()) {
            return SparseVector.empty();
        }
        int[] indices = new int[freqs.size()];
        int idx = 0;
        for (Integer id : freqs.keySet()) {
            indices[idx++] = id;
        }
        Arrays.sort(indices);

        double effectiveAvgLen = avgLen > 0.0 ? avgLen : 90.0;
        double norm = 1.0 - b + b * (docLen / effectiveAvgLen);
        float[] values = new float[indices.length];
        for (int i = 0; i < indices.length; i++) {
            int f = freqs.get(indices[i]);
            double tf = (f * (k1 + 1.0)) / (f + k1 * norm);
            values[i] = (float) tf;
        }
        return new SparseVector(indices, values);
    }

    @Override
    public SparseVector encodeQuery(String text) {
        if (text == null || text.isBlank()) {
            return SparseVector.empty();
        }
        String[] parts = SPLIT.split(text.toLowerCase(Locale.ROOT));
        Map<Integer, Boolean> seen = new HashMap<>();
        for (String tok : parts) {
            if (tok.length() < minTermLength) {
                continue;
            }
            seen.put(termId(tok), Boolean.TRUE);
        }
        if (seen.isEmpty()) {
            return SparseVector.empty();
        }
        int[] indices = new int[seen.size()];
        int idx = 0;
        for (Integer id : seen.keySet()) {
            indices[idx++] = id;
        }
        Arrays.sort(indices);
        float[] values = new float[indices.length];
        Arrays.fill(values, 1.0f);
        return new SparseVector(indices, values);
    }

    static int termId(String normalizedToken) {
        return normalizedToken.hashCode() & 0x7fffffff;
    }

    @Override
    public boolean usesIdfModifier() {
        return true;
    }

    @Override
    public String vectorName() {
        return vectorName;
    }

    @Override
    public boolean enabled() {
        return enabled;
    }
}
