# OCR in the ingest worker

One OCR step for all documents without text: DjVu files and scanned PDFs. No script before
the ingest is necessary.

| Class (`core/.../ingest/`) | Task |
|---|---|
| `OcrEngine` | Tesseract processes on one shared pool, language choice, invisible text layer |
| `DjvuConverter` | DjVu → PDF, then `OcrEngine`. See [djvu-converter.md](djvu-converter.md). |
| `ScannedPdfOcr` | Finds the scanned pages of a PDF without text, then `OcrEngine` |

## Data path

```
QdrantBackend.ingest
   |
   +-- DjVu content? ------------------------ yes --+
   +-- PDF with scanned pages without text? - yes --+--> one FULL job --> "queued" (0 chunks)
   |                                                              |
   no                                                             v
   |                                              IngestWorker: sidecar healthy?
   v                                                              v
normal path (no change)                           OCR --> text chunks + page images
```

## Which PDF pages get OCR

A page gets OCR when all of these are true:

1. Images cover at least half of the page (sum of all images, because a scan can be cut in strips).
2. The page has fewer than 150 characters. A release stamp is not a text layer.
3. The page has no invisible text. Invisible text shows an earlier OCR.

OCR starts only when at least 20 % of all pages are such pages. Fewer are the blank pages and
photographs of a document that has text. **Limit:** a short scanned appendix in a long typed
report gets no OCR.

The check reads no image. Measured on 94 PDFs (2026-12-31): usually less than 0.15 s, at most
0.9 s per file. It runs in the ingest request, for each PDF.

## Settings

| Env | Default | Meaning |
|---|---|---|
| `INGEST_OCR_THREADS` | `16` | OCR processes at the same time, over all documents. One page = one process = one CPU, at `nice 10`. |
| `INGEST_OCR_LANG` | `auto` | Or a fixed Tesseract list, for example `deu` |
| `INGEST_OCR_PAGE_TIMEOUT_SECONDS` | `240` | For each tool call |
| `INGEST_PDF_OCR_ENABLED` | `true` | `false`: a scanned PDF gets page images and no text, as before |
| `INGEST_PDF_OCR_MIN_CHARS` | `150` | See rule 2 |
| `INGEST_PDF_OCR_MIN_IMAGE_SHARE` | `0.5` | See rule 1 |
| `INGEST_PDF_OCR_MIN_MISSING_SHARE` | `0.2` | See above |
| `INGEST_PDF_OCR_MAX_PAGES` | `5000` | A larger PDF gets no OCR |
| `INGEST_PDF_OCR_MAX_OUTPUT_BYTES` | `419430400` | Maximum size of the PDF with text |

The older names `INGEST_DJVU_OCR_THREADS`, `INGEST_DJVU_OCR_LANG` and
`INGEST_DJVU_PAGE_TIMEOUT_SECONDS` still work. The compose file passes the first three rows
except the timeout, plus `INGEST_PDF_OCR_ENABLED`.

## Language

`auto` does the OCR of 12 sample pages with `rus+eng` and counts the letters. Less than 25 %
Cyrillic = `eng`, less than 60 % = `rus+eng`, else `rus`.

- All samples agree: the document gets this language.
- The samples disagree (a translation bound with its original): each page gets its own
  language, and `ocr_lang` is `rus+eng`. All pages are then read twice.
- `rus` data is not installed: `eng`.

`auto` knows only these two alphabets. A German or Chinese scan needs its Tesseract package in
the image and a fixed `INGEST_OCR_LANG`; this setting is for the whole server, not per file.

## Behavior to know

- **Page images do not change.** The text layer is invisible. The tests compare the pixels.
- **Payload.** `text_layer=tesseract`, or `mixed` when other pages have their own text. `ocr_lang`.
- **Failures.** A page where the OCR fails keeps its image, and the log names it. When all pages
  fail, the job fails: an ingest without text must not look complete.
- **No `tesseract` on the PATH:** scanned PDFs are ingested as before, with one warning in the log.
- **Memory.** Each OCR thread renders one page in the Java heap: gray, 300 dpi, at most 40
  megapixels. The renderer of the visual side has a memory gate; this one has only the thread limit.
- **Retries do not repeat the OCR** (`<upload root>/.jobs/<jobId>/.derived/`).
- **A scanned PDF is not searchable before its job ends.** Before, it was never searchable as text.
- **Documents that are already in a knowledge base do not change.** Ingest them again to add text.

## Tests

`ScannedPdfOcrTest`, `DjvuConverterTest` and two tests in `QdrantBackendTest`. They need
`tesseract` (CI installs it) and are skipped without it.
