package org.hayden.backend;

/**
 * One row in the {@code list_knowledge_bases} response.
 *
 * <p>{@code vectors} / {@code dim} report the chunk-side single-vector
 * collection's stats. {@code visualIndexEnabled} flags whether the KB also
 * has a ColPali page index (a sibling {@code <kb>_pages} collection); when
 * true, {@code visualIndexPages} reports the page count.
 */
public record KnowledgeBaseSummary(
        String backend,
        String id,
        String name,
        Long vectors,
        Integer dim,
        Boolean visualIndexEnabled,
        Long visualIndexPages,
        Boolean lexicalIndexEnabled) {

    /** Back-compat: chunk-only summary, no visual or lexical info. */
    public KnowledgeBaseSummary(String backend, String id, String name, Long vectors, Integer dim) {
        this(backend, id, name, vectors, dim, false, null, false);
    }

    /** Back-compat: 7-arg ctor without lexical flag. */
    public KnowledgeBaseSummary(String backend, String id, String name, Long vectors, Integer dim,
                                Boolean visualIndexEnabled, Long visualIndexPages) {
        this(backend, id, name, vectors, dim, visualIndexEnabled, visualIndexPages, false);
    }

    /** Convenience: rebuild this summary with visual-index info attached (preserving lexical flag). */
    public KnowledgeBaseSummary withVisualIndex(boolean enabled, Long pages) {
        return new KnowledgeBaseSummary(backend, id, name, vectors, dim, enabled, pages, lexicalIndexEnabled);
    }

    /** Convenience: rebuild this summary with lexical-index info attached. */
    public KnowledgeBaseSummary withLexicalIndex(boolean enabled) {
        return new KnowledgeBaseSummary(backend, id, name, vectors, dim,
                visualIndexEnabled, visualIndexPages, enabled);
    }
}
