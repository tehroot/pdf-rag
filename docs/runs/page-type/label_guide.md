# Page-type labels (page-type-v1 §2): give each page ONE primary type

subject text   : body text (prose) about a subject; can hold a small figure, table or equation
forms          : report documentation page (SF 298 / DD 1473), distribution statement page, notices,
                 distribution or mailing lists, DTIC/DDC cover sheets, accession forms
front matter   : title page, thesis approval/signature page, table of contents, list of figures/tables,
                 acknowledgments, abstract-only page, preface, glossary/acronym list, nomenclature
references     : reference list, bibliography, list of URLs/citations
code           : program listing (Fortran, C, Ada, VHDL, Lisp, shell, assembly, pseudo-code listing)
equations      : the page is mostly mathematics (derivations, formulas)
tables         : mostly a table or data listing (numbers in rows/columns)
plots          : mostly an x-y plot, curves, histogram, chart with axes
circuits / diagrams : schematic, block diagram, timing diagram, flowchart, wiring, drawing of parts
photos / figures    : photograph, micrograph, scanned image, map, picture, other figure without axes
blank          : empty or near-empty page, "this page intentionally left blank"
OCR noise      : not a type of page content; use ONLY if the image is so degraded that no type can be told
mixed          : two or more types with about equal area, none dominant

Rules: primary = the type that covers most of the page area / is its purpose. A page with a
figure and a caption is the figure type. Also list secondary types present (0-3).
Mark unsure=true when you hesitate between two types.
