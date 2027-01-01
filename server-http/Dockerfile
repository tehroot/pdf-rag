# Build + runtime image for the Streamable HTTP MCP transport.
#
# Two-stage build: Maven container compiles the project and produces the
# Quarkus fast-jar layout under server-http/target/quarkus-app; the runtime
# stage copies that into a JRE-only image.

FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src

# 1. POMs only, then the dependencies in their own layer. This layer changes only when a
#    POM changes, so the layer cache (local Docker, and the GitHub Actions cache of the CI
#    `docker` job) keeps it across source changes: fewer Maven Central downloads, fewer
#    HTTP 429 refusals. Every <module> of the parent POM needs its pom.xml here, or Maven
#    stops with "Child module ... does not exist" (server-search, added in P2).
COPY pom.xml ./
COPY core/pom.xml ./core/
COPY server-stdio/pom.xml ./server-stdio/
COPY server-search/pom.xml ./server-search/
COPY server-http/pom.xml ./server-http/
# The project's own modules (org.hayden) are not in a repository yet: exclude them.
# quarkus:go-offline adds the Quarkus build-time (deployment) artifacts.
RUN mvn -B -q -pl server-http -am -DexcludeGroupIds=org.hayden \
        dependency:go-offline \
    && mvn -B -q -pl server-http -am quarkus:go-offline

# 2. The sources, then the build. -am pulls core in as a dependency.
COPY core/src ./core/src
COPY server-http/src ./server-http/src
RUN mvn -B -pl server-http -am package -DskipTests

# --------------------------------------------------------------------------

FROM eclipse-temurin:21-jre AS runtime
WORKDIR /app

# OCR of DjVu files and scanned PDFs (docs/components/ocr.md). tesseract-ocr brings eng and osd.
RUN apt-get update \
    && apt-get install -y --no-install-recommends djvulibre-bin tesseract-ocr tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

# Quarkus fast-jar layout — copy the WHOLE quarkus-app directory; the runner
# expects lib/, app/, and quarkus/ siblings of quarkus-run.jar.
COPY --from=build /src/server-http/target/quarkus-app /app

EXPOSE 8080

# Defaults; override via compose / docker run -e.
ENV QUARKUS_HTTP_HOST=0.0.0.0 \
    QUARKUS_HTTP_PORT=8080 \
    INGEST_DEFAULT_VISUAL_INDEX=true

HEALTHCHECK --interval=20s --timeout=4s --start-period=30s --retries=3 \
    CMD wget --spider -q http://localhost:8080/q/health || exit 1

ENTRYPOINT ["java", "-jar", "quarkus-run.jar"]
