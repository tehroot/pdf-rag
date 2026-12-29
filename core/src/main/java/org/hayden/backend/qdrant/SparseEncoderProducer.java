package org.hayden.backend.qdrant;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.enterprise.inject.Produces;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.ingest.IngestException;

/**
 * Selects the active {@link SparseEncoder} implementation from
 * {@code ingest.sparse.mode} ({@code bm25} today; {@code learned} in the Neu plan).
 */
@ApplicationScoped
public class SparseEncoderProducer {

    @ConfigProperty(name = "ingest.sparse.mode", defaultValue = "bm25")
    String mode;

    @Produces
    @ApplicationScoped
    public SparseEncoder sparseEncoder(Bm25SparseEncoder bm25) {
        if (mode == null || mode.isBlank() || "bm25".equalsIgnoreCase(mode.trim())) {
            return bm25;
        }
        throw new IngestException(
                "Unsupported ingest.sparse.mode '" + mode + "' (expected 'bm25')");
    }
}
