# DjvuConverter

`core/.../ingest/DjvuConverter.java`. Makes a PDF with a searchable text layer from a
DjVu file, inside the ingest worker. After that, the document is a normal PDF for the
text side and for the visual side.

## Data path

```
directory scan / upload / ZIP / URL / inline
      |
      v
QdrantBackend.ingest ---- isDjvu? (content, not name) ---- no --> normal path
      | yes
      | requireAvailable(): tools on the PATH, feature on --> else error, nothing queued
      | <kb>_pages is created, source is snapshotted
      v
queue: one FULL job --> answer "queued" (0 chunks; the text is not searchable yet)
      |
      v
IngestWorker --> sidecar healthy? --> DjvuConverter.convert
                                        1. djvused: page count
                                        2. OCR of 12 sample pages: which alphabet?
                                        3. per page, on the shared pool:
                                           ddjvu -> page image -> tesseract -> text layer
                                           ddjvu -> page PDF  --> PDFBox adds the text
                                        4. PDFBox merges, checks the page count
      |
      v
doIngest: text chunks + page images (no change)
```

## Settings

| Env | Default | Meaning |
|---|---|---|
| `INGEST_DJVU_ENABLED` | `true` | `false`: a DjVu file is refused with a clear error |
| `INGEST_DJVU_MAX_PAGES` | `5000` | Larger documents fail |
| `INGEST_DJVU_COLOR_DPI` | `200` | Color pages become a JPEG of at most this resolution. Bitonal pages keep theirs. |
| `INGEST_DJVU_MAX_OUTPUT_BYTES` | `419430400` | Maximum converted PDF size (bytes) before loading into heap. |

Threads, language and timeout of the OCR: [ocr.md](ocr.md), shared with scanned PDFs. Tools: `djvulibre-bin`, `tesseract-ocr`,
`tesseract-ocr-rus` (the `server-http` image installs them; 89 MB). Other languages need
their own package. `server-stdio` uses the tools of the machine that it runs on.

## Behavior to know

- **Language.** See [ocr.md](ocr.md#language).
- **Complete or failed.** A page that `ddjvu` cannot decode fails the document. A page
  where only the OCR fails keeps its image and has no text; the log names it.
- **Retries do not repeat the OCR.** The PDF stays in `<upload root>/.jobs/<jobId>/.derived/`
  until the job ends.
- **Payload.** `filename` and `source` stay the DjVu file. `content_type` is
  `application/pdf`. New keys: `converted_from=djvu`, `text_layer=tesseract`, `ocr_lang`
  (preserved across retries via sibling `ocr_lang.txt`).
- **The text layer of the DjVu file is not used.** The OCR is always new.
- **Directory scans now accept `.djvu` and `.djv` by default.** A scan of a folder that
  holds a DjVu file and a PDF of the same document ingests both.
- **A job holds one ingest worker during the OCR.** Many DjVu files at once delay PDF jobs.
- **Scanned PDFs** use the same OCR step, see [ocr.md](ocr.md).
- **Security.** `ddjvu` is a C++ parser, and it reads files from outside as the container
  user. Each call has a timeout and gets no shell. There is no other sandbox.
- **Open WebUI backend.** Not connected: it gets the DjVu file as it is.

## Tests

`DjvuConverterTest` and `QdrantBackendTest#ingest_djvu_...`. They need the tools and are
skipped without them; CI installs them. The Russian test also needs `rus.traineddata`.
