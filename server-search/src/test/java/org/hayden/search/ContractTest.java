package org.hayden.search;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.fasterxml.jackson.dataformat.yaml.YAMLMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import com.networknt.schema.JsonSchema;
import com.networknt.schema.JsonSchemaFactory;
import com.networknt.schema.SpecVersion;
import com.networknt.schema.ValidationMessage;
import org.hayden.backend.qdrant.UuidV5;
import org.hayden.search.api.ErrorBody;
import org.hayden.search.api.ErrorCode;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.File;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.UUID;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * C1: real server-search bodies, produced by the services with WireMock
 * backends, validated against {@code openapi/search-v1.yaml} (OpenAPI 3.1 =
 * JSON Schema 2020-12). No running server.
 */
class ContractTest {

    static JsonNode components;
    static final ObjectMapper JSON = new ObjectMapper();
    static final JsonSchemaFactory FACTORY = JsonSchemaFactory.getInstance(SpecVersion.VersionFlag.V202012);

    @TempDir
    Path tmp;
    WireMockServer mock;
    Fixture fx;

    @BeforeAll
    static void loadContract() throws Exception {
        String path = System.getProperty("contract.file", "../openapi/search-v1.yaml");
        JsonNode root = new YAMLMapper().readTree(new File(path));
        assertThat(root.path("openapi").asText()).startsWith("3.1");
        components = root.get("components");
    }

    @BeforeEach
    void start() throws Exception {
        mock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        mock.start();
        fx = new Fixture(mock, tmp);
    }

    @AfterEach
    void stop() {
        mock.stop();
    }

    /** A schema that is {@code #/components/schemas/<name>} of the contract. */
    static JsonSchema schema(String name) {
        ObjectNode w = JSON.createObjectNode();
        w.put("$schema", "https://json-schema.org/draft/2020-12/schema");
        w.set("components", components);
        w.put("$ref", "#/components/schemas/" + name);
        return FACTORY.getSchema(w);
    }

    static Set<ValidationMessage> validate(String schemaName, Object body) {
        return schema(schemaName).validate(JSON.valueToTree(body));
    }

    static void assertValid(String schemaName, Object body) {
        assertThat(validate(schemaName, body)).as("%s: %s", schemaName, JSON.valueToTree(body)).isEmpty();
    }

    @Test
    void searchResponse_fusion_noMap() {
        fx.stubAll(11);
        var r = fx.search.search(Fixture.searchBody(",\"top_k\":5"));
        assertValid("SearchResponseInternal", r);
    }

    @Test
    void searchResponse_withMap_andPublicProjection() throws Exception {
        LookupFixtureWriter.writeGeneration(tmp.resolve("map"), "g1", List.of(
                new LookupFixtureWriter.Entry(UUID.fromString(UuidV5.forPage(Fixture.DOC, 4)), 1.0, 0.0, 65535)), true);
        MapLookupTest.refresh(fx.maps);
        fx.stubAll(11);
        var r = fx.search.search(Fixture.searchBody(""));
        assertValid("SearchResponseInternal", r);

        // The broker's public projection = the internal body minus `internal`.
        ObjectNode pub = JSON.valueToTree(r);
        pub.remove("internal");
        assertThat(schema("SearchResponse").validate(pub)).isEmpty();
        // The internal body is NOT a valid public response: the split is enforced.
        assertThat(validate("SearchResponse", r)).isNotEmpty();
    }

    @Test
    void searchResponse_textOnlyFallback() {
        fx.stubAll(11);
        mock.stubFor(post(urlEqualTo("/embed_query")).willReturn(aResponse().withStatus(500)));
        assertValid("SearchResponseInternal", fx.search.search(Fixture.searchBody("")));
    }

    @Test
    void overlay_and_health() throws Exception {
        fx.stubAll(11);
        fx.storePage(Fixture.DOC, 4, Fixture.PAGE_PX, Fixture.PAGE_PX);
        fx.search.search(Fixture.searchBody(""));
        assertValid("Overlay", fx.overlay.overlay(Fixture.RID, Fixture.DOC, 4));
        assertValid("Health", fx.health.health());
    }

    @Test
    void everyErrorCode_isInTheContract_andViceVersa() {
        Set<String> inYaml = new TreeSet<>();
        components.at("/schemas/Error/properties/error/properties/code/enum").forEach(n -> inYaml.add(n.asText()));
        // Broker-only codes (pdf-rag-api Lambda: 401, 429, 503 home offline): server-search never sends them.
        components.at("/schemas/Error/properties/error/properties/code/x-broker-only").forEach(n -> inYaml.remove(n.asText()));
        // Edge-only codes (the site's WAF rate rules: 429 rate_limited): neither server nor broker sends them.
        components.at("/schemas/Error/properties/error/properties/code/x-edge-only").forEach(n -> inYaml.remove(n.asText()));
        Set<String> inCode = new TreeSet<>();
        Arrays.stream(ErrorCode.values()).forEach(c -> inCode.add(c.wire()));
        assertThat(inCode).isEqualTo(inYaml);
        for (ErrorCode c : ErrorCode.values()) assertValid("Error", ErrorBody.of(c));
    }

    @Test
    void schemas_refuseExtraFields_andBadValues() throws Exception {
        fx.stubAll(11);
        ObjectNode hit = (ObjectNode) JSON.valueToTree(fx.search.search(Fixture.searchBody(""))).at("/hits/0");
        assertThat(schema("Hit").validate(hit)).isEmpty();

        ObjectNode leak = hit.deepCopy();
        leak.put("source", "/host/tank/x.pdf");
        assertThat(schema("Hit").validate(leak)).as("extra field").isNotEmpty();

        ObjectNode badMap = hit.deepCopy();
        badMap.set("map", JSON.readTree("{\"x\":1.5,\"y\":0,\"topic\":1}"));
        assertThat(schema("Hit").validate(badMap)).as("x outside [0, 1]").isNotEmpty();

        assertThat(schema("SearchRequest").validate(JSON.readTree(
                "{\"request_id\":\"" + Fixture.RID + "\",\"query\":\"q\",\"top_k\":5,\"mode\":\"auto\"}"))).isEmpty();
        assertThat(schema("SearchRequest").validate(JSON.readTree(
                "{\"request_id\":\"" + Fixture.RID + "\",\"query\":\"q\",\"filter\":{}}"))).isNotEmpty();
        assertThat(schema("SearchRequest").validate(JSON.readTree(
                "{\"request_id\":\"" + Fixture.RID + "\",\"query\":\"q\",\"mode\":\"colpali_only\"}"))).isNotEmpty();

        // The public body (browser → broker): no request_id, no deadline.
        assertThat(schema("PublicSearchRequest").validate(JSON.readTree(
                "{\"query\":\"q\",\"top_k\":5,\"mode\":\"text_only\"}"))).isEmpty();
        assertThat(schema("PublicSearchRequest").validate(JSON.readTree(
                "{\"request_id\":\"" + Fixture.RID + "\",\"query\":\"q\"}"))).as("request_id is the broker's").isNotEmpty();
        assertThat(schema("PublicSearchRequest").validate(JSON.readTree(
                "{\"query\":\"q\",\"deadline_ms\":1}"))).isNotEmpty();
    }
}
