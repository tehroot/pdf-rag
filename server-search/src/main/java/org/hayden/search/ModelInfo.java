package org.hayden.search;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.ColPaliClient;
import org.hayden.ingest.IngestException;
import org.hayden.search.api.Models;

import java.util.concurrent.atomic.AtomicReference;

/**
 * Model provenance for responses. The visual name comes from the sidecar
 * {@code /info} (cached after the first success); the sidecar reports no
 * revision, so it comes from config ({@code SEARCH_COLPALI_REVISION}).
 */
@ApplicationScoped
public class ModelInfo {

    static final int NAME_MAX = 128;

    @Inject
    ColPaliClient sidecar;

    @Inject
    ChunkPipeline chunks;

    @ConfigProperty(name = "search.models.visual.revision", defaultValue = "")
    String visualRevision;

    /** After a failed /info call, wait this long before the next try (healthz must stay fast). */
    static final long RETRY_AFTER_MS = 30_000;

    private final AtomicReference<String> visualName = new AtomicReference<>();
    private final java.util.concurrent.atomic.AtomicLong nextTryMs = new java.util.concurrent.atomic.AtomicLong();

    public Models models() {
        String v = visualName.get();
        long now = System.currentTimeMillis();
        long next = nextTryMs.get();
        if (v == null && now >= next && nextTryMs.compareAndSet(next, now + RETRY_AFTER_MS)) {
            try {
                ColPaliClient.SidecarInfo info = sidecar.getInfo();
                if (info != null && info.model_name != null) {
                    v = clip(info.model_name);
                    visualName.compareAndSet(null, v);
                }
            } catch (IngestException e) {
                // informational only; "unknown" until the sidecar answers
            }
        }
        String rev = visualRevision == null || visualRevision.isBlank() ? null : clip(visualRevision.strip());
        return new Models(new Models.Visual(v == null ? "unknown" : v, rev),
                new Models.Text(clip(String.valueOf(chunks.embedModelName()))));
    }

    private static String clip(String s) {
        return s.length() <= NAME_MAX ? s : s.substring(0, NAME_MAX);
    }
}
