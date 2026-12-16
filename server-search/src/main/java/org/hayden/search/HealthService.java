package org.hayden.search;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.ingest.IngestException;
import org.hayden.search.api.HealthBody;
import org.hayden.search.map.MapLookup;
import org.hayden.search.map.MapLookupHolder;

import java.util.List;

/** {@code GET /healthz}: ready = the sidecar answers and the public KB collection exists. */
@ApplicationScoped
public class HealthService {

    @Inject
    ColPaliPipeline pages;

    @Inject
    QdrantClient qdrant;

    @Inject
    ModelInfo models;

    @Inject
    MapLookupHolder maps;

    @ConfigProperty(name = "search.public.kbs")
    List<String> publicKbs;

    @ConfigProperty(name = "search.index.generation")
    String indexGeneration;

    public HealthBody health() {
        boolean ready;
        try {
            ready = pages.sidecarHealthy() && qdrant.getCollection(publicKbs.get(0)) != null;
        } catch (IngestException e) {
            ready = false;
        }
        MapLookup m = maps.current();
        return new HealthBody(ready, models.models(), indexGeneration, m == null ? null : m.generation(),
                pages.splitStatus());
    }
}
