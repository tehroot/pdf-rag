# Page-type labels (page-type-v1 §2): give each page ONE primary type

subject text   : body text (prose) about a subject. Prose with equations inside it, or prose with a small
                 figure or a small table, is subject text (list the equation/figure/table as secondary)
forms          : report documentation page (SF 298 / DD 1473), distribution statement page, notices,
                 distribution or mailing lists, DTIC/DDC cover sheets, accession forms
front matter   : title page, thesis approval/signature page, table of contents, list of figures/tables,
                 acknowledgments, abstract-only page, preface, glossary/acronym list, nomenclature
references     : reference list, bibliography, list of URLs/citations
code           : program listing (Fortran, C, Ada, VHDL, Lisp, shell, assembly, pseudo-code listing)
equations      : the page is mostly mathematics: formulas and derivations with only short connecting
                 phrases. If the prose carries the page and equations sit inside it, it is subject text
tables         : mostly a table or data listing (numbers in rows/columns)
plots          : mostly an x-y plot, curves, histogram, chart with axes
circuits / diagrams : schematic, block diagram, timing diagram, flowchart, wiring, drawing of parts
photos / figures    : photograph, micrograph, scanned image, map, picture, other figure without axes
blank          : empty or near-empty page, "this page intentionally left blank"
unreadable     : use ONLY if the image is so degraded that no type can be told
mixed          : two or more types with about equal area, none dominant

Rules: primary = the type that covers most of the page area / is its purpose. A page that is mostly a
figure with its caption is the figure type; a page that is mostly prose with a figure in it is subject text. Also list secondary types present (0-3).
Mark unsure=true when you hesitate between two types.
