package org.hayden.backend.qdrant;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import java.net.URI;
import java.time.Duration;
import java.util.Optional;

/**
 * The second Qdrant instance of the split query (P5 step 5f): it holds only the
 * pooled vectors ({@code pooled_rows}, {@code pooled_cols}) of each visual KB in
 * {@code <kb>_pages_pooled}, on NVMe. The main instance keeps every vector
 * (source of truth, option (a) of docs/plans/pooled-nvme-split-code-v1.md), so
 * any fault here falls back to the single-instance query.
 *
 * <p>A holder bean and not a qualified CDI producer: a producer of a
 * normal-scoped bean cannot return null, and "not configured" is the normal
 * state on every host without the NVMe tier. {@link #configured()} is false
 * when {@code ingest.qdrant-pooled.url} is missing, blank or {@code off}.
 *
 * <p>Config values are {@code Optional}: SmallRye treats an empty value as
 * missing, and an empty {@code defaultValue} on a plain String fails startup.
 */
@ApplicationScoped
public class PooledQdrant {

    private static final Logger LOG = Logger.getLogger(PooledQdrant.class);

    static final String POOLED_SUFFIX = "_pooled";

    @ConfigProperty(name = "ingest.qdrant-pooled.url")
    Optional<String> url;

    /** Falls back to the main key when absent (one key pair serves both instances). */
    @ConfigProperty(name = "ingest.qdrant-pooled.api-key")
    Optional<String> apiKey;

    @ConfigProperty(name = "ingest.qdrant.api-key")
    Optional<String> mainApiKey;

    /** Container gRPC port of the pooled instance (the host publishes it as 6336). */
    @ConfigProperty(name = "ingest.qdrant-pooled.grpc-port", defaultValue = "6334")
    int grpcPort;

    /** Timeout of the split prefetch call; past it the query falls back. */
    @ConfigProperty(name = "ingest.qdrant-pooled.query-timeout-ms", defaultValue = "3000")
    long queryTimeoutMs;

    @ConfigProperty(name = "ingest.qdrant.connect-timeout-seconds", defaultValue = "10")
    long connectTimeoutSeconds;

    @ConfigProperty(name = "ingest.qdrant.request-timeout-seconds", defaultValue = "120")
    long requestTimeoutSeconds;

    @ConfigProperty(name = "ingest.qdrant.upsert-transport", defaultValue = "grpc")
    String upsertTransport;

    @Inject
    ObjectMapper objectMapper;

    private QdrantClient client;
    private QdrantGrpcUpserter upserter;

    /** CDI constructor. */
    public PooledQdrant() {
    }

    /** Tests and tools: wrap a ready client (null = not configured). */
    public PooledQdrant(QdrantClient client, Duration queryTimeout) {
        this.client = client;
        this.queryTimeoutMs = queryTimeout == null ? 3000 : queryTimeout.toMillis();
    }

    @PostConstruct
    void init() {
        String u = url.map(String::trim).orElse("");
        if (u.isEmpty() || "off".equalsIgnoreCase(u)) {
            LOG.info("Pooled Qdrant instance: not configured (split query and dual write are off)");
            return;
        }
        String key = apiKey.filter(k -> !k.isBlank())
                .orElse(mainApiKey.filter(k -> !k.isBlank()).orElse(""));
        String host = URI.create(u).getHost();
        this.upserter = "grpc".equalsIgnoreCase(upsertTransport)
                ? new QdrantGrpcUpserter(host, grpcPort, key, requestTimeoutSeconds) : null;
        this.client = new QdrantClient(u, key, connectTimeoutSeconds, requestTimeoutSeconds,
                objectMapper, upserter, upsertTransport);
        LOG.infof("Pooled Qdrant instance: %s (gRPC %s:%d, query timeout %d ms)",
                u, host, grpcPort, queryTimeoutMs);
    }

    @PreDestroy
    void close() {
        if (upserter != null) {
            upserter.close();
        }
    }

    /** True when a pooled instance is configured. */
    public boolean configured() {
        return client != null;
    }

    /** The client of the pooled instance; null when not {@link #configured()}. */
    public QdrantClient client() {
        return client;
    }

    /** Timeout of the split prefetch call. */
    public Duration queryTimeout() {
        return Duration.ofMillis(queryTimeoutMs);
    }

    /** {@code <kb>_pages_pooled}. */
    public static String collectionName(String kbName) {
        return ColPaliPipeline.pagesCollectionName(kbName) + POOLED_SUFFIX;
    }
}
