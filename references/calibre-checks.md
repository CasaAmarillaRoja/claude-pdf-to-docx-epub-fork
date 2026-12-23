# Everything Calibre's Check Book can report

Read from the program itself (Calibre 9.16, `calibre.ebooks.oeb.polish.check`), so that an EPUB from this skill never surprises the user when they open it there. Each fault has been planted in a good EPUB or judged by where the skill's files come from.

How to read the columns: **E** error, **W** warning, **I** note. "Can we cause it?" says where a conversion could bring the fault in; "Prevented by" names the step that stops it. `validate_epub.py` runs Calibre's own check when Calibre is installed. Without Calibre it looks for the faults marked ● itself.

After a new Calibre version, run `validate_epub.py` on a finished book: a new kind of message shows up there. Then add it here.

## Text files

| Message | | What it does to a reader | Can we cause it? | Prevented by |
|---|---|---|---|---|
| The file … is empty ● | E | a blank page, or a style that never applies | yes: an empty `--css` file | `polish_epub.py` takes an empty stylesheet out |
| Parsing failed (XML or HTML) ● | E | the chapter may not open | only by hand edits after Pandoc | `polish_epub.py` stops on broken XML |
| Could not decode; encoding not UTF-8 | E/W | wrong characters | no: everything is written in UTF-8 | |
| Private entities, invalid entity ● | E | the chapter may not open | no: Pandoc writes the characters | |
| Named entities present (`&nbsp;`) ● | W | shown as code in some readers | no: the same | |
| Invalid or missing namespace | E | the chapter may not open | no | |
| Filename contains unsafe characters ● | W | file not found on some readers | only files added by hand: Pandoc renames images | names with a-z, 0-9, `-`, `_` only |
| File too large (over 260 KB) ● | I | old readers fail or turn pages slowly | **yes: one long chapter, or the notes of a scholarly book** | `polish_epub.py` goes on in a second file, between two paragraphs or two notes, and mends the links |
| Duplicate id ● | E | a link goes to the wrong place | hand-written ids | ids are unique in `book.html` |
| Invalid id ● | W | the link or contents entry may not work | **yes: every heading with an accent** (`capítulo-1`), because Pandoc makes ids from headings | `polish_epub.py` renames them, and every link to them |
| Bare text in body tag ● | E | text without style, or hidden | hand edits | every paragraph has its own element |

## Links

| Message | | Can we cause it? | Prevented by |
|---|---|---|---|
| Link points to a location not present in the target file ● | W | **yes**: a link to a picture in another chapter file; pictures' bookmarks lost on the way through Word | `polish_epub.py` mends the first, `format_docx.py` the second; what is left is an error here |
| The linked resource does not exist; link is a folder; wrong upper or lower case ● | W | hand-written links | an error here |
| The link is empty ● | W | hand edits | delete the link, keep its words |
| Link uses file://; points outside the book ● | W | links copied from a computer | remove them |
| Link points to a file that is not a text document ● | W | a link straight to an image | link to the figure's id |
| Invalid character in link; malformed URL | W/E | web addresses broken across lines in the PDF | join them in `replacements` |
| File is not referenced; not in the spine; not in the manifest ● | W | files added by hand after Pandoc | always go through Pandoc |
| MIME type does not match the file ● | W | an image with the wrong extension | name images by what they are |
| Bookmarks file present | I | only if the book was opened in Calibre's viewer and saved | deliver the file the script wrote |

Web links are tested only when the user asks Calibre to do so.

## Package (content.opf)

Wrong root or version, missing metadata, manifest or spine, empty or unknown ids, wrong or double cover, wrong contents item, item without href, no NCX reference, no navigation document or an empty one, listed file missing ●, item listed twice, no unique or an empty identifier, spine item that is not text: all **E**. Pandoc writes this file, so they come only from editing it by hand; `epubcheck` finds them too. A book without any heading has an empty contents: give it one `<h1>`.

Non-linear items in the spine ● (**W**): readers put such pages anywhere. Pandoc does not write them.

## Images and fonts

| Message | | Can we cause it? | Prevented by |
|---|---|---|---|
| Image is in the CMYK colorspace ● | W | **yes: photographs in PDFs made for the printer** | `polish_epub.py` converts them to RGB with `sips` (macOS) or ImageMagick; it names any it could not |
| Invalid image ● | E | an image cut short | make it again with `pdftoppm` |
| Not a valid font; font may not be embedded; CSS name differs from the font's | E/W | only if fonts are embedded | the skill embeds none |

## Stylesheets

Calibre runs stylelint. Every one of these is shown as an error, and one stylesheet can give dozens.

| Rule | Means | Note |
|---|---|---|
| `no-descending-specificity` ● | a general rule stands after a more particular one for the same element | **the one that happened**: `.verse p + p` before `.table p`. Particular rules (`.x p + p`, `.x.y p`) go at the end |
| `no-duplicate-selectors` ● | the same selector written twice | in one block; inside an `@media` of its own it may be repeated |
| `no-empty-source` ●, `block-no-empty`, `comment-no-empty` | an empty file, `<style>`, rule or comment | Pandoc's empty `<style>` elements are removed |
| `property-no-unknown` | not standard CSS | `hanging-indent`: use a negative `text-indent` with `padding-left` |
| `unit-no-unknown`, `color-no-invalid-hex`, `function-no-unknown`, `annotation-no-unknown`, `at-rule-no-unknown`, `media-feature-name-no-unknown`, `selector-type-no-unknown`, `selector-pseudo-class-no-unknown`, `selector-pseudo-element-no-unknown` | misspelt, or known to one reader only | prefixed properties such as `-webkit-hyphens` pass |
| `declaration-block-no-duplicate-properties`, `…-duplicate-custom-properties`, `…-shorthand-property-overrides` | a value set twice, or `margin` after `margin-left` | two different values one after the other are allowed, as a fallback |
| `font-family-no-missing-generic-family-keyword`, `font-family-no-duplicate-names` | a list of fonts without `serif` or `sans-serif` at the end | |
| `custom-property-no-missing-var-function`, `function-calc-no-unspaced-operator`, `function-linear-gradient-no-nonstandard-direction`, `named-grid-areas-no-invalid` | `--x` without `var()`, `calc(1em+2px)`, old gradients, broken grids | not needed in a book |
| `keyframe-block-no-duplicate-selectors`, `keyframe-declaration-no-important` | animations | not needed in a book |
| `no-duplicate-at-import-rules`, `no-invalid-position-at-import-rule` | `@import` twice, or not at the top | use a second `--css` |
| `no-extra-semicolons`, `no-invalid-double-slash-comments`, `no-irregular-whitespace`, `string-no-newline`, and any syntax error ● (unclosed block) | typing slips; `//` is not a comment in CSS | |

`assets/epub.css` passes them all. Pandoc's own stylesheet, which it puts in when no `--css` is given, does not: always give `--css`. The other risk is a stylesheet written for one book (`book.css`): run `validate_epub.py` after every change to it. On a computer without Calibre only the rules marked ● are checked, so say so.
