# server-search: the public search service (P2 code, P5 step 5b deploy).
# Build from the repo root:  docker build -f server-search/Dockerfile .
# No MCP, no ingest (see docs/components/server-search.md). Runs on the C240 through
# the compose overlay docker-compose.public.yml.
#
# Two-stage build, the same layout as server-http/Dockerfile.

FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src

# 1. POMs only, then the dependencies in their own layer (cached across source changes).
#    Every <module> of the parent POM needs its pom.xml here, or Maven stops with
#    "Child module ... does not exist" (PR #19).
COPY pom.xml ./
COPY core/pom.xml ./core/
COPY server-stdio/pom.xml ./server-stdio/
COPY server-http/pom.xml ./server-http/
COPY server-search/pom.xml ./server-search/
# The project's own modules (org.hayden) are not in a repository yet: exclude them.
RUN mvn -B -q -pl server-search -am -DexcludeGroupIds=org.hayden \
        dependency:go-offline \
    && mvn -B -q -pl server-search -am quarkus:go-offline

# 2. The sources, then the build. -am pulls core in as a dependency.
COPY core/src ./core/src
COPY server-search/src ./server-search/src
RUN mvn -B -pl server-search -am package -DskipTests

# --------------------------------------------------------------------------

FROM eclipse-temurin:21-jre AS runtime
WORKDIR /app
COPY --from=build /src/server-search/target/quarkus-app /app

EXPOSE 8085
# Inside a container the service must listen on all interfaces; the compose overlay
# publishes it on the host loopback only (127.0.0.1:8085).
ENV SEARCH_BIND=0.0.0.0 \
    SEARCH_PORT=8085

# A TCP probe with the bash builtin (the JRE image has no wget). /healthz itself calls
# the sidecar and Qdrant, which a liveness probe should not depend on.
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
    CMD bash -c '</dev/tcp/127.0.0.1/8085' || exit 1

ENTRYPOINT ["java", "-jar", "quarkus-run.jar"]
