package org.hayden.jobs;

/**
 * What a queued job actually runs.
 *
 * <p>{@code FULL} runs both pipelines (text + visual) inside one job. A DjVu
 * document uses it, because its text exists only after the conversion (OCR)
 * in the worker. For a PDF the text side runs synchronously at submit and only
 * {@code VISUAL} work is queued. Jobs persisted before the visual split
 * deserialize without a kind and are normalized to FULL, so they recover
 * through the original path.
 */
public enum JobKind {
    /** Run text + visual pipelines in the worker (DjVu documents, old persisted jobs). */
    FULL,
    /** Visual side only: render → VLM embed → upsert pages. */
    VISUAL
}
