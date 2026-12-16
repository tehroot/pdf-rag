package org.hayden.search;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.dataformat.yaml.YAMLMapper;
import jakarta.ws.rs.DELETE;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.HEAD;
import jakarta.ws.rs.PATCH;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.PUT;
import jakarta.ws.rs.Path;
import org.junit.jupiter.api.Test;

import java.io.File;
import java.io.IOException;
import java.lang.reflect.Method;
import java.net.URISyntaxException;
import java.nio.file.Files;
import java.util.Iterator;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * T1 / public-search §10 gate: the JAX-RS routes of this module are exactly the
 * operations of {@code openapi/search-v1.yaml} (4 routes). The live check
 * (any other path → 404) stays on the LAN run.
 */
class RouteListTest {

    @Test
    void jaxrsRoutes_equalTheContractOperations() throws Exception {
        Set<String> code = new TreeSet<>();
        for (Class<?> c : moduleClasses()) {
            Path classPath = c.getAnnotation(Path.class);
            if (classPath == null) continue;
            for (Method m : c.getDeclaredMethods()) {
                String verb = verb(m);
                if (verb == null) continue;
                Path sub = m.getAnnotation(Path.class);
                code.add(verb + " " + classPath.value() + (sub == null ? "" : sub.value()));
            }
        }

        Set<String> contract = new TreeSet<>();
        JsonNode paths = new YAMLMapper()
                .readTree(new File(System.getProperty("contract.file", "../openapi/search-v1.yaml")))
                .get("paths");
        for (Iterator<String> p = paths.fieldNames(); p.hasNext(); ) {
            String path = p.next();
            for (Iterator<String> v = paths.get(path).fieldNames(); v.hasNext(); ) {
                String verb = v.next();
                if (List.of("get", "post", "put", "delete", "patch", "head").contains(verb)) {
                    contract.add(verb.toUpperCase() + " " + path);
                }
            }
        }

        assertThat(contract).hasSize(4);
        assertThat(code).isEqualTo(contract);
    }

    private static String verb(Method m) {
        if (m.isAnnotationPresent(GET.class)) return "GET";
        if (m.isAnnotationPresent(POST.class)) return "POST";
        if (m.isAnnotationPresent(PUT.class)) return "PUT";
        if (m.isAnnotationPresent(DELETE.class)) return "DELETE";
        if (m.isAnnotationPresent(PATCH.class)) return "PATCH";
        if (m.isAnnotationPresent(HEAD.class)) return "HEAD";
        return null;
    }

    /** Every main class of this module (target/classes), not test classes and not core. */
    private static List<Class<?>> moduleClasses() throws IOException, URISyntaxException {
        java.nio.file.Path root = java.nio.file.Path.of(
                SearchState.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        try (Stream<java.nio.file.Path> files = Files.walk(root)) {
            return files.filter(f -> f.toString().endsWith(".class"))
                    .map(f -> root.relativize(f).toString().replace(File.separatorChar, '.').replaceAll("\\.class$", ""))
                    .<Class<?>>map(n -> {
                        try {
                            return Class.forName(n, false, RouteListTest.class.getClassLoader());
                        } catch (ClassNotFoundException e) {
                            throw new IllegalStateException(e);
                        }
                    })
                    .toList();
        }
    }
}
