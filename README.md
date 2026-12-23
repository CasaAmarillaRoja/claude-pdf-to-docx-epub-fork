# claude-pdf-to-docx-epub

A Claude Code skill and scripts for converting book-length PDFs (monographs, edited volumes,
scholarly books), including scans and two-page spreads, into:

- an editable DOCX with real Word footnotes, book paragraph styles, chapters on new pages
  and note numbers that restart per chapter like the print edition; and
- a reflowable EPUB 3 whose footnotes are clickable pop-ups (Apple Books, Kobo, Kindle,
  Thorium) and link back to the text in every other reader.

The PDF is first reconstructed into semantic HTML, with paragraphs, headings, notes,
quotations, lists, small caps, margin numbers, figures, bibliography and index recovered
from Poppler's positioned text (after repairing fonts whose text map is wrong). Pandoc
then writes both outputs from that one source. The HTML is checked against the PDF
itself, for its words and for its structure, and each output is validated against the
HTML.

## Install

```bash
git clone https://github.com/DuckTapeKiller/claude-pdf-to-docx-epub.git ~/.claude/skills/claude-pdf-to-docx-epub
```

The folder, the repository and the skill are all called `claude-pdf-to-docx-epub`. `SKILL.md` has the complete workflow, and its commands use that folder path.

## Use

Ask Claude Code to convert a PDF book to DOCX and EPUB, and give it the path to the PDF.

## Update

```bash
git -C ~/.claude/skills/claude-pdf-to-docx-epub pull
```

## Pipeline

```text
PDF ─ pdf_to_html.py ─> book.html ─ check_text.py + check_structure.py (against the PDF)
book.html ─ pandoc ─> raw.docx ─ format_docx.py ─> final.docx ─ validate_docx.py
book.html ─ pandoc ─> raw.epub ─ polish_epub.py ─> book.epub  ─ validate_epub.py + epubcheck
```

## Scripts

| Script | Purpose |
|---|---|
| `scripts/scan_to_pdf.py` | For scans: turns sideways and upside-down pages upright, splits two-page spreads, straightens the pages, reads them with Apple Vision and Tesseract (a page Vision hangs on is left to Tesseract and named), votes word by word, takes note markers, type sizes, italics and figures from the pixels, and writes a PDF the other scripts can read, plus sheets of what is still in doubt. |
| `scripts/vision_ocr.swift`, `scripts/spell_check.swift` | Its helpers on macOS, built on first use. |
| `scripts/pdf_to_html.py` | Reconstructs semantic HTML from the PDF and writes a JSON report of every decision to review (garbled fonts, removed running heads, headings, bookmarks, notes, hyphenation, tables). |
| `scripts/repair_text_layer.py` | Corrects fonts whose Unicode map contradicts their glyph names (wrong case, small caps) in a copy of the PDF; run automatically by `pdf_to_html.py`. |
| `scripts/check_text.py` | Compares the HTML with `pdftotext` output to catch dropped, duplicated or glued text. |
| `scripts/check_structure.py` | Checks the HTML's structure against the PDF: contents and bookmarks vs headings, bibliography and index sections, notes that swallowed text, note numbering, skipped pages and images, missing pages, language. |
| `scripts/format_docx.py` | Applies book styles, chapter sections, per-chapter note numbering and custom note marks to Pandoc's DOCX without breaking Word's XML. |
| `scripts/validate_docx.py` | Checks package integrity, schema order, footnotes, bookmarks and text. |
| `scripts/polish_epub.py` | Normalises EPUB notes for pop-ups and back links, applies the printed labels, removes Pandoc's empty styles. |
| `scripts/validate_epub.py` | Checks package, links, notes in both directions, labels, TOC and text (complements epubcheck). |
| `assets/epub.css` | Reflowable book stylesheet. |

The Python scripts use only the standard library.

## Requirements

Python 3.9+, Pandoc 3.x and Poppler (macOS: `brew install pandoc poppler`).
Scanned books also need ImageMagick and Tesseract (`brew install imagemagick tesseract tesseract-lang`),
and read best on macOS with the Xcode command line tools, for Apple Vision and the spell checker.
Optional: epubcheck, Calibre, LibreOffice.

## Scope

The supplied PDF is the only source. The workflow does not substitute another edition and
does not discard difficult pages; anything it cannot reconstruct is reported.
