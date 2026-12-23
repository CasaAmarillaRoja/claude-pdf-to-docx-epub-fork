#!/usr/bin/env python3
"""Polish a Pandoc EPUB 3 so that its notes work in every reading system.

Pandoc marks note references with epub:type="noteref" and notes with
<aside epub:type="footnote">, which Apple Books, Kobo, Kindle and Thorium
show as pop-ups.  This pass makes the result robust everywhere:

* each note reference is wrapped in <sup> and carries role="doc-noteref";
* each note starts with its label linked back to the reference
  (Pandoc 3.9 and later emit neither the number nor the back link, which
  leaves readers without pop-ups with unnumbered notes and no way back);
* with --source, labels are copied from the reconstructed HTML, so the
  EPUB shows exactly the marks printed in the PDF (per-chapter or
  continuous numbering, symbols such as "*");
* Pandoc's empty inline <style> elements are removed;
* data-custom-style attributes (from DOCX input) also become CSS classes;
* chapter files get their heading as <title> instead of "ch001.xhtml";
* the places where printed pages begin (epub:type="pagebreak") are listed in
  the navigation document, so "go to page 84" follows the printed book;
* ids with accents or other signs, which Pandoc makes out of headings
  ("capítulo-1"), become plain ones, with every link to them;
* images in the printer's colours (CMYK), which some readers cannot show, are
  converted to RGB; an empty stylesheet is taken out;
* a chapter file too long for older readers (Calibre's limit is 260 KB) goes on
  in a second file, broken between two paragraphs, with its notes and links.

Only Pandoc's own, regular markup is edited, and every changed file is
re-parsed as XML before the EPUB is written.  mimetype stays the first,
uncompressed entry.
"""
from __future__ import annotations

import argparse
import copy
import html
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote
import xml.etree.ElementTree as ET

EMPTY_STYLE = re.compile(r'\s*<style\b[^>]*>\s*</style>\s*', re.IGNORECASE)
NOTEREF = re.compile(r'<a\b(?P<attrs>[^>]*\bepub:type="noteref"[^>]*)>(?P<body>.*?)</a>', re.S)
ASIDE = re.compile(r'<aside\b(?P<attrs>[^>]*\bepub:type="(?:footnote|endnote|rearnote)"[^>]*)>(?P<body>.*?)</aside>', re.S)
BACKLINK = re.compile(r'<a\b[^>]*\bclass="[^"]*\bfootnote-back\b[^"]*"[^>]*>.*?</a>\.?\s*', re.S)
# Pandoc's DOCX reader keeps Word's footnote mark as a span: empty for an
# automatic number, the symbol itself for a custom mark such as "*".
DOCX_NOTE_MARK = re.compile(r'<span\b[^>]*data-custom-style="Footnote Reference"[^>]*>(?P<mark>.*?)</span>\s*', re.S)
CUSTOM_STYLE_TAG = re.compile(r'<(?P<tag>[a-z]+)\b(?P<attrs>[^>]*\bdata-custom-style="(?P<style>[^"]+)"[^>]*)>')
TITLE = re.compile(r'<title>(?P<title>[^<]*)</title>')
HEADING = re.compile(r'<h[1-3]\b[^>]*>(?P<text>.*?)</h[1-3]>', re.S)
OPENING_P = re.compile(r'^(?P<lead>\s*(?:<div\b[^>]*>\s*)*)<p\b(?P<attrs>[^>]*)>', re.S)
ATTR = re.compile(r'\b(?P<name>[\w:-]+)="(?P<value>[^"]*)"')


def attrs_of(text: str) -> dict[str, str]:
    return {m.group('name'): html.unescape(m.group('value')) for m in ATTR.finditer(text)}


def add_attr(attrs: str, name: str, value: str) -> str:
    if re.search(rf'\b{re.escape(name)}="', attrs):
        return attrs
    return f'{attrs} {name}="{html.escape(value, quote=True)}"'


def add_class(attrs: str, cls: str) -> str:
    match = re.search(r'\bclass="([^"]*)"', attrs)
    if match is None:
        return f'{attrs} class="{cls}"'
    classes = match.group(1).split()
    if cls in classes:
        return attrs
    return attrs[:match.start(1)] + ' '.join(classes + [cls]) + attrs[match.end(1):]


def slug(name: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')


def plain(fragment: str) -> str:
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', fragment))).strip()


class SourceLabels(HTMLParser):
    """Labels of the noteref links of the reconstructed HTML, in order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.labels: list[str] = []
        self._text: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == 'a' and dict(attrs).get('epub:type') == 'noteref':
            self._text = []

    def handle_endtag(self, tag):
        if tag == 'a' and self._text is not None:
            self.labels.append(''.join(self._text).strip())
            self._text = None

    def handle_data(self, data):
        if self._text is not None:
            self._text.append(data)


def nav_document(zf: zipfile.ZipFile) -> str | None:
    opf_path = ET.fromstring(zf.read('META-INF/container.xml')).find('.//{*}rootfile').get('full-path')
    for item in ET.fromstring(zf.read(opf_path)).iter('{http://www.idpf.org/2007/opf}item'):
        if 'nav' in (item.get('properties') or '').split():
            return posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), unquote(item.get('href'))))
    return None


def spine_documents(zf: zipfile.ZipFile) -> list[str]:
    container = ET.fromstring(zf.read('META-INF/container.xml'))
    opf_path = container.find('.//{*}rootfile').get('full-path')
    opf = ET.fromstring(zf.read(opf_path))
    base = posixpath.dirname(opf_path)
    items = {i.get('id'): posixpath.normpath(posixpath.join(base, unquote(i.get('href'))))
             for i in opf.iter('{http://www.idpf.org/2007/opf}item')}
    return [items[r.get('idref')] for r in opf.iter('{http://www.idpf.org/2007/opf}itemref')]


PAGEBREAK = re.compile(r'<span\b(?P<attrs>[^>]*\bepub:type="pagebreak"[^>]*)>')


def add_page_list(nav_name: str, nav: str, documents: list[tuple[str, str]]) -> tuple[str, int]:
    """A page-list for the navigation document, in reading order."""
    rows = []
    for name, text in documents:
        for mark in PAGEBREAK.finditer(text):
            values = attrs_of(mark.group('attrs'))
            if values.get('id') and values.get('aria-label'):
                href = posixpath.relpath(name, posixpath.dirname(nav_name) or '.')
                rows.append(f'<li><a href="{html.escape(href)}#{html.escape(values["id"])}">{html.escape(values["aria-label"])}</a></li>')
    if not rows or 'epub:type="page-list"' in nav:
        return nav, 0
    block = ('<nav epub:type="page-list" role="doc-pagelist" id="page-list" hidden="hidden">\n<ol>\n'
             + '\n'.join(rows) + '\n</ol>\n</nav>\n')
    at = nav.rindex('</body>')
    return nav[:at] + block + nav[at:], len(rows)


def relink(documents: dict[str, str]) -> tuple[dict[str, str], int]:
    """Pandoc follows links to headings and spans into other chapter files, but not links to
    figures: "#plate-3" is left pointing at an id that is in another file."""
    home: dict[str, str] = {}
    for name, text in documents.items():
        for found in re.findall(r'<[a-zA-Z][^<>]*?\sid="([^"]+)"', text):
            home.setdefault(found, name)
    changed, count = {}, 0
    for name, text in documents.items():
        own = set(re.findall(r'<[a-zA-Z][^<>]*?\sid="([^"]+)"', text))

        def fix(match: re.Match) -> str:
            nonlocal count
            target = html.unescape(unquote(match[1]))
            if target in own or target not in home:
                return match[0]
            count += 1
            return f'href="{html.escape(posixpath.relpath(home[target], posixpath.dirname(name) or "."))}#{match[1]}"'

        new = in_tags(r'href="#([^"]+)"', fix, text)
        if new != text:
            changed[name] = new
    return changed, count


XHTML, OPS = 'http://www.w3.org/1999/xhtml', 'http://www.idpf.org/2007/ops'
INLINE = {'m': 'http://www.w3.org/1998/Math/MathML', 'svg': 'http://www.w3.org/2000/svg'}
FILE_LIMIT = 240 * 1024


def split_document(name: str, text: str, taken: set[str], limit: int = FILE_LIMIT) -> list[tuple[str, str]]:
    """One long chapter file as several: [(file name, text)]. The breaks fall between blocks (never
    right after a heading), each part keeps the sections around it and gets the notes it refers to.
    taken: the file names already in the book."""
    if len(text.encode('utf-8')) <= limit or re.search(r'<(?:\w+:)?(?:foreignObject|annotation-xml)\b', text):
        return [(name, text)]
    for prefix, space in (('', XHTML), ('epub', OPS), ('xlink', 'http://www.w3.org/1999/xlink'), *INLINE.items()):
        ET.register_namespace(prefix, space)
    tag = lambda el: el.tag.rsplit('}', 1)[-1] if isinstance(el.tag, str) else ''
    size = lambda el: len(ET.tostring(el, encoding='utf-8'))
    root = ET.fromstring(text.encode('utf-8'))
    body = root.find(f'{{{XHTML}}}body')
    notes_box, notes = None, {}
    for holder in root.iter():
        for child in list(holder):
            if tag(child) == 'section' and {'footnotes', 'endnotes'} & set((child.get(f'{{{OPS}}}type') or '').split()):
                if notes_box is not None:
                    return [(name, text)]
                notes_box = child
                notes = {a.get('id'): a for a in child if a.get('id')}
                holder.remove(child)
    if notes_box is None and any(tag(a) == 'aside' for a in root.iter()):
        return [(name, text)]       # not Pandoc's own layout: left alone

    # the blocks in order, each with the sections it stands in
    blocks: list[tuple[list[ET.Element], ET.Element]] = []

    def walk(el: ET.Element, around: list[ET.Element]) -> None:
        for child in el:
            if tag(child) in ('section', 'div') and size(child) > limit // 4 and not (child.text or '').strip() \
                    and not any((c.tail or '').strip() for c in child) and any(tag(c) not in ('span', 'a') for c in child):
                walk(child, around + [child])
            else:
                blocks.append((around, child))
    walk(body, [])
    if any((el.tail or '').strip() for _, el in blocks) or (body.text or '').strip():
        return [(name, text)]

    def leads(el: ET.Element) -> bool:
        """A heading, a page number, or a section with nothing else in it: it belongs to what follows."""
        if tag(el) in ('span', 'a') or re.fullmatch(r'h[1-6]', tag(el)):
            return True
        return tag(el) in ('section', 'div', 'header') and len(el) > 0 and not (el.text or '').strip() \
            and all(leads(c) and not (c.tail or '').strip() for c in el)

    weights = []
    for _, el in blocks:
        cited = {unquote(a.get('href')[1:]) for a in el.iter(f'{{{XHTML}}}a') if (a.get('href') or '').startswith('#')}
        weights.append(size(el) + sum(size(notes[i]) for i in cited if i in notes))

    parts: list[list[int]] = [[]]
    weight, left = 0, sum(weights)      # of this part so far; of everything not yet in a finished part
    share = left / max(2, -(-left // int(limit * .8)))
    for at, (_, el) in enumerate(blocks):
        here = parts[-1]
        if here and (weight + weights[at] / 2 > share or weight + weights[at] > limit * .95):
            # "… as he wrote:" stays with the quotation, and the quotation with the sentence that
            # goes on after it, unless that makes the file much longer
            tied = (''.join(blocks[here[-1]][1].itertext()).rstrip().endswith(':') or 'noindent' in (el.get('class') or '').split()) \
                and weight + weights[at] < min(share * 1.25, limit * .95)
            carried = []        # what stands right above the break and belongs to what follows
            while len(here) > len(carried) and leads(blocks[here[-1 - len(carried)]][1]):
                carried.append(here[-1 - len(carried)])
            if not tied and len(carried) < len(here):
                parts[-1] = here[:len(here) - len(carried)]
                left -= sum(weights[k] for k in parts[-1])
                parts.append(carried[::-1])
                weight = sum(weights[k] for k in carried)
                share = left / max(1, -(-left // int(limit * .8)))
        parts[-1].append(at)
        weight += weights[at]
    if len(parts) == 1:
        return [(name, text)]

    header = text[:text.index('<html')]
    used: set[int] = set()
    placed: set[str] = set()
    result = []
    for number, part in enumerate(parts):
        new = ET.Element(root.tag, root.attrib)
        new.text = root.text
        for child in root:
            if child is not body:
                new.append(copy.deepcopy(child))
        page = ET.SubElement(new, body.tag, body.attrib)
        page.text = '\n'
        open_now: list[tuple[ET.Element, ET.Element]] = []       # (section of the original, its copy here)
        for k in part:
            around, el = blocks[k]
            while open_now and [o for o, _ in open_now] != around[:len(open_now)]:
                open_now.pop()
            for section in around[len(open_now):]:
                attributes = {a: v for a, v in section.attrib.items() if a != 'id' or id(section) not in used}
                used.add(id(section))
                box = ET.SubElement(open_now[-1][1] if open_now else page, section.tag, attributes)
                box.text, box.tail = '\n', '\n'
                open_now.append((section, box))
            (open_now[-1][1] if open_now else page).append(el)
        if notes_box is not None:
            wanted = {unquote(a.get('href')[1:]) for a in page.iter(f'{{{XHTML}}}a') if (a.get('href') or '').startswith('#')}
            mine = [i for i in notes if i not in placed and (i in wanted or number == len(parts) - 1)]
            placed.update(mine)
            if mine:
                box = ET.SubElement(page, notes_box.tag, {a: v for a, v in notes_box.attrib.items() if a != 'id' or number == 0})
                box.text, box.tail = '\n', '\n'
                for child in notes_box:
                    if child.get('id') in mine or not child.get('id'):
                        box.append(copy.deepcopy(child))
        # <span/> is right in XML, but a reader that takes the file for HTML never closes it
        markup = re.sub(r'<(?!(?:area|base|br|col|embed|hr|img|input|link|meta|param|source|track|wbr)\b)([a-zA-Z][\w:.-]*)((?:\s[^<>]*?)?)\s*/>',
                        r'<\1\2></\1>', ET.tostring(new, encoding='unicode'))
        for prefix, space in INLINE.items():        # <m:math> back to <math xmlns="…">
            markup = markup.replace(f' xmlns:{prefix}="{space}"', '')
            markup = re.sub(rf'<{prefix}:(math|svg)\b', rf'<\1 xmlns="{space}"', markup)
            markup = re.sub(rf'<(/?){prefix}:', r'<\1', markup)
        stem, ext = posixpath.splitext(name)
        file, n = name, 1
        while number and file in taken:
            n += 1
            file = f'{stem}-{n}{ext}'
        taken.add(file)
        result.append((file, header + markup + '\n'))
    return result


CONTENT = {     # what a manifest item must declare when its file holds it
    'mathml': r'<(?:\w+:)?math\b', 'svg': r'<(?:\w+:)?svg\b',
    'scripted': r'<(?:script|form|input|button|select|textarea)\b',
    'remote-resources': r'<(?:img|audio|video|source|iframe|object|embed)\b[^>]*\s(?:src|data)="https?:'}


def add_to_package(opf: str, opf_name: str, parts: list[tuple[str, str]]) -> str:
    """List the new files in the manifest and, after the one they continue, in the spine."""
    base = posixpath.dirname(opf_name)
    name = parts[0][0]
    item = next(m for m in re.finditer(r'<item\b[^>]*/>', opf)
                if posixpath.normpath(posixpath.join(base, unquote(html.unescape(attrs_of(m[0]).get('href', ''))))) == name)
    ident, declared = attrs_of(item[0])['id'], (attrs_of(item[0]).get('properties') or '').split()
    spine = next(m for m in re.finditer(r'<itemref\b[^>]*/>', opf) if attrs_of(m[0]).get('idref') == ident)
    ids = set(re.findall(r'\sid="([^"]*)"', opf))

    def properties(text: str, first: bool) -> str:
        kept = [p for p in declared if (re.search(CONTENT[p], text) if p in CONTENT else first)]
        return f' properties="{" ".join(kept)}"' if kept else ''

    own = re.sub(r'\sproperties="[^"]*"', '', item[0])
    items = re.sub(r'\s*/>$', '', own) + properties(parts[0][1], True) + ' />'
    refs, n = '', 1
    for file, text in parts[1:]:
        n += 1
        while f'{ident}-{n}' in ids:
            n += 1
        items += (f'\n    <item id="{ident}-{n}" href="{html.escape(quote(posixpath.relpath(file, base or ".")))}"'
                  f' media-type="application/xhtml+xml"{properties(text, False)} />')
        refs += f'\n    <itemref idref="{ident}-{n}" />'
    opf = opf[:spine.end()] + refs + opf[spine.end():]
    return opf[:item.start()] + items + opf[item.end():]


def in_tags(pattern: str, change, text: str) -> str:
    """re.sub inside the tags only: a book on computing prints href="#x" as words."""
    return re.sub(r'<[a-zA-Z][^<>]*>', lambda m: re.sub(pattern, change, m[0]), text)


def repoint(name: str, text: str, family: dict[str, str], home: dict[tuple[str, str], str]) -> str:
    """Links into a file that was split. The ids of Pandoc's notes are the same in every chapter
    (fn1, fn2 …), so a target is looked for in the parts of the file the link led to.
    family: each part's first file; home: (first file, id) to the part that has it now."""
    def fix(m: re.Match) -> str:
        if re.match(r'[a-z][a-z0-9+.-]*:', m[2]):
            return m[0]
        led_to = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(html.unescape(m[2])))) if m[2] else name
        file = home.get((family.get(led_to, ''), html.unescape(unquote(m[3]))))
        if file is None:
            return m[0]
        path = '' if file == name else posixpath.relpath(file, posixpath.dirname(name) or '.')
        return f'{m[1]}{html.escape(path)}#{m[3]}"'
    return in_tags(r'(\s(?:href|src)=")([^"#]*)#([^"]+)"', fix, text)


VALID_ID = re.compile(r'[A-Za-z][A-Za-z0-9_:.-]*')


def plain_ids(documents: dict[str, str]) -> tuple[dict[str, str], int]:
    """Give every id letters, digits and - _ : . only, and change the links to it: Calibre
    reports the others, and some readers do not follow them. documents: every XHTML and NCX file."""
    ids = {html.unescape(v) for text in documents.values() for v in re.findall(r'<[^>]*?\sid="([^"]*)"', text)}
    taken = {i for i in ids if VALID_ID.fullmatch(i)}
    new: dict[str, str] = {}
    for old in sorted(ids - taken):
        base = unicodedata.normalize('NFKD', old.replace('ß', 'ss').replace('æ', 'ae').replace('œ', 'oe').replace('ø', 'o'))
        base = re.sub(r'[^A-Za-z0-9_:.-]+', '-', base.encode('ascii', 'ignore').decode()).strip('-')
        base = base if re.match(r'[A-Za-z]', base) else f'id-{base}'.rstrip('-')
        name, n = base, 2
        while name in taken:
            name, n = f'{base}-{n}', n + 1
        taken.add(name)
        new[old] = name
    if not new:
        return {}, 0
    changed = {}
    for file, text in documents.items():
        def own(m: re.Match) -> str:
            old = html.unescape(m[2])
            return f'{m[1]}{new[old]}"' if old in new else m[0]

        def link(m: re.Match) -> str:
            old = unquote(html.unescape(m[3]))
            return f'{m[1]}{m[2]}#{new[old]}"' if old in new and not re.match(r'[a-z][a-z0-9+.-]*:', m[2]) else m[0]

        def tag(m: re.Match) -> str:
            t = re.sub(r'(\s(?:id|for)=")([^"]*)"', own, m[0])
            t = re.sub(r'(\s(?:href|src)=")([^"#]*)#([^"]+)"', link, t)
            return re.sub(r'(\saria-(?:labelledby|describedby)=")([^"]*)"',
                          lambda a: a[1] + ' '.join(new.get(html.unescape(i), i) for i in a[2].split()) + '"', t)
        fresh = re.sub(r'<[a-zA-Z][^>]*>', tag, text)
        if fresh != text:
            changed[file] = fresh
    return changed, len(new)


def is_cmyk(data: bytes) -> bool:
    """A JPEG with four colour channels."""
    at = 2
    while data[:2] == b'\xff\xd8' and at + 9 < len(data):
        if data[at] != 0xFF:
            return False
        kind = data[at + 1]
        if kind == 0xFF:
            at += 1
            continue
        if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):
            return data[at + 9] == 4
        at += 2 + (0 if kind == 0x01 or 0xD0 <= kind <= 0xD8 else int.from_bytes(data[at + 2:at + 4], 'big'))
    return False


def to_rgb(data: bytes) -> bytes | None:
    """The same JPEG in RGB, by macOS's sips or ImageMagick; None when neither can."""
    srgb = Path('/System/Library/ColorSync/Profiles/sRGB Profile.icc')
    with tempfile.TemporaryDirectory() as folder:
        old, new = Path(folder) / 'cmyk.jpg', Path(folder) / 'rgb.jpg'
        old.write_bytes(data)
        for command in ([['sips', '--matchTo', str(srgb), '-s', 'format', 'jpeg', '-s', 'formatOptions', '92', str(old), '--out', str(new)]] if srgb.exists() else []) \
                + [['magick', str(old), '-colorspace', 'sRGB', '-quality', '92', str(new)]]:
            if shutil.which(command[0]) and subprocess.run(command, capture_output=True).returncode == 0 \
                    and new.exists() and new.stat().st_size and not is_cmyk(new.read_bytes()):
                return new.read_bytes()
    return None


def drop_empty_stylesheets(zf: zipfile.ZipFile, names: set[str], text_of) -> tuple[dict[str, str], set[str]]:
    """An empty stylesheet (nothing, or only comments) goes, with the links to it."""
    empty = {n for n in zf.namelist() if n.lower().endswith('.css')
             and not re.sub(r'/\*.*?\*/', '', zf.read(n).decode('utf-8', 'replace'), flags=re.S).strip()}
    changed = {}
    for name in [n for n in names if empty and n.endswith(('.xhtml', '.html', '.opf'))]:
        def gone(m: re.Match) -> str:
            href = attrs_of(m[0]).get('href')
            return '' if href and posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(href))) in empty else m[0]
        text = text_of(name)
        fresh = re.sub(r'\s*<(?:link|item)\b[^>]*/>', gone, text)
        if fresh != text:
            changed[name] = fresh
    return changed, empty


def polish_document(text: str, labels: list[str] | None, cursor: list[int],
                    counter: list[int]) -> tuple[str, dict]:
    """Normalise one XHTML file.

    labels/cursor: source labels and the position reached in them.
    counter: next automatic note number when there is no source; Word does
    not count custom marks, so symbols do not advance it.
    """
    stats = {'styles': 0, 'refs': 0, 'notes': 0}
    text, stats['styles'] = EMPTY_STYLE.subn('\n', text)

    custom_marks: dict[str, str] = {}
    for note in ASIDE.finditer(text):
        mark = DOCX_NOTE_MARK.search(note.group('body'))
        note_id = attrs_of(note.group('attrs')).get('id')
        if note_id and mark and plain(mark.group('mark')):
            custom_marks[note_id] = plain(mark.group('mark'))

    # this script writes the label into both links; Pandoc writes an arrow, or no link back
    finished = bool(re.search(r'class="footnote-back" role="doc-backlink">(?:\d+|[*†‡§¶#]+)</a>\. ', text))
    note_labels: dict[str, str] = {}
    note_refs: dict[str, str] = {}

    def fix_ref(match: re.Match) -> str:
        attrs = match.group('attrs')
        values = attrs_of(attrs)
        href = values.get('href', '')
        if labels is not None:
            if cursor[0] >= len(labels):
                raise RuntimeError('the EPUB has more note references than the source HTML')
            label = labels[cursor[0]]
            cursor[0] += 1
        elif href[1:] in custom_marks:
            label = custom_marks[href[1:]]
        elif finished:      # polished before: its labels stand
            label = plain(match.group(0)) or '*'
        else:
            label = str(counter[0])
            counter[0] += 1
        if href.startswith('#'):
            note_labels[href[1:]] = label
            if values.get('id'):
                note_refs.setdefault(href[1:], values['id'])
        attrs = add_attr(attrs, 'role', 'doc-noteref')
        stats['refs'] += 1
        return f'<a{attrs}><sup>{html.escape(label)}</sup></a>'

    text = NOTEREF.sub(fix_ref, text)

    def fix_note(match: re.Match) -> str:
        attrs = match.group('attrs')
        values = attrs_of(attrs)
        note_id = values.get('id', '')
        label = note_labels.get(note_id) or re.sub(r'^\D*', '', note_id) or '*'
        ref_id = note_refs.get(note_id, '')
        body = DOCX_NOTE_MARK.sub('', BACKLINK.sub('', match.group('body')))
        back = (f'<a href="#{ref_id}" class="footnote-back" role="doc-backlink">{html.escape(label)}</a>'
                if ref_id else f'<span class="footnote-label">{html.escape(label)}</span>')
        opening = OPENING_P.match(body)
        if opening:
            body = (body[:opening.end()] + back + '. ' + body[opening.end():].lstrip())
        else:
            body = f'\n<p class="footnote-label">{back}.</p>{body}'
        role = 'doc-endnote' if 'endnote' in values.get('epub:type', '') else 'doc-footnote'
        attrs = add_class(add_attr(attrs, 'role', role), 'footnote')
        stats['notes'] += 1
        return f'<aside{attrs}>{body}</aside>'

    text = ASIDE.sub(fix_note, text)

    def fix_custom(match: re.Match) -> str:
        return f'<{match.group("tag")}{add_class(match.group("attrs"), slug(match.group("style")))}>'

    text = CUSTOM_STYLE_TAG.sub(fix_custom, text)

    # the anchor of a page that opens with a heading belongs above the heading, not under it
    text = re.sub(r'(<h1\b(?:(?!</h1>).)*</h1>)(\s*(?:<(?:div|p|blockquote|section)\b[^>]*>\s*)*)(<span\b[^>]*epub:type="pagebreak"[^>]*>\s*</span>|<span\b[^>]*epub:type="pagebreak"[^>]*/>)',
                  r'\3\1\2', text, flags=re.S)

    title = TITLE.search(text)
    heading = HEADING.search(text)
    if title and heading and re.fullmatch(r'(ch\d+|title_page|nav)\.x?html', title.group('title').strip()):
        name = plain(re.sub(r'<a\b[^>]*epub:type="noteref".*?</a>', '', heading.group('text'), flags=re.S))
        if name:
            text = text[:title.start('title')] + html.escape(name) + text[title.end('title'):]
    return text, stats


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--epub', required=True, type=Path, help='EPUB written by Pandoc')
    parser.add_argument('--out', type=Path, help='output EPUB (default: replace --epub)')
    parser.add_argument('--source', type=Path,
                        help='reconstructed book HTML; its noteref labels become the EPUB labels')
    parser.add_argument('--numbering', choices=['chapter', 'continuous'], default='chapter',
                        help='without --source: restart note numbers in every chapter file '
                             '(Pandoc\'s behaviour) or number them through the whole book')
    args = parser.parse_args()

    source = args.epub.resolve()
    output = (args.out or source).resolve()
    labels = None
    if args.source:
        collector = SourceLabels()
        collector.feed(args.source.read_text(encoding='utf-8'))
        labels = collector.labels

    totals = {'styles': 0, 'refs': 0, 'notes': 0}
    cursor, counter = [0], [1]
    with zipfile.ZipFile(source) as zin:
        order = spine_documents(zin)
        changed: dict[str, bytes] = {}
        for name in order + [n for n in zin.namelist() if n.endswith(('.xhtml', '.html')) and n not in order]:
            if name in changed or name not in zin.namelist():
                continue
            text = zin.read(name).decode('utf-8')
            if args.numbering == 'chapter':
                counter[0] = 1
            polished, stats = polish_document(text, labels if name in order else None, cursor, counter)
            for key in totals:
                totals[key] += stats[key]
            if polished != text:
                try:
                    ET.fromstring(polished.encode('utf-8'))
                except ET.ParseError as error:
                    sys.exit(f'{name}: polishing produced invalid XML ({error}); nothing was written')
                changed[name] = polished.encode('utf-8')
        text_of = lambda n: (changed[n] if n in changed else zin.read(n)).decode('utf-8')
        opf_name = ET.fromstring(zin.read('META-INF/container.xml')).find('.//{*}rootfile').get('full-path')
        nav_file, added, split_files = nav_document(zin), [], 0
        family: dict[str, str] = {}
        names_now = set(zin.namelist())
        for name in list(order):
            if name == nav_file or name not in zin.namelist():
                continue
            parts = split_document(name, text_of(name), names_now)
            if len(parts) > 1:
                split_files += 1
                more = [n for n, _ in parts[1:]]
                changed.update({n: t.encode('utf-8') for n, t in parts})
                family.update({n: name for n, _ in parts})
                changed[opf_name] = add_to_package(text_of(opf_name), opf_name, parts).encode('utf-8')
                order[order.index(name) + 1:order.index(name) + 1] = more
                added += more
        if added:
            home = {(first, html.unescape(found)): name for name, first in family.items()
                    for found in re.findall(r'<[^>]*?\sid="([^"]+)"', text_of(name))}
            for name in order + [n for n in zin.namelist() if n.endswith('.ncx') or n == nav_file]:
                text = text_of(name)
                fresh = repoint(name, text, family, home)
                if fresh != text:
                    changed[name] = fresh.encode('utf-8')
        known = set(zin.namelist()) | set(added)
        relinked, _ = relink({n: changed[n].decode('utf-8') if n in changed else zin.read(n).decode('utf-8')
                              for n in order if n in known})
        changed.update({name: text.encode('utf-8') for name, text in relinked.items()})
        nav_name, pages = nav_document(zin), 0
        if nav_name:
            text = changed[nav_name].decode('utf-8') if nav_name in changed else zin.read(nav_name).decode('utf-8')
            documents = [(n, changed[n].decode('utf-8') if n in changed else zin.read(n).decode('utf-8'))
                         for n in order if n != nav_name and n in known]
            text, pages = add_page_list(nav_name, text, documents)
            if pages:
                ET.fromstring(text.encode('utf-8'))
                changed[nav_name] = text.encode('utf-8')
        if labels is not None and cursor[0] != len(labels):
            sys.exit(f'the source HTML has {len(labels)} note references but the EPUB has {cursor[0]}; '
                     'nothing was written')

        without, empty = drop_empty_stylesheets(zin, known, text_of)
        changed.update({name: text.encode('utf-8') for name, text in without.items()})
        marked = [n for n in zin.namelist() + added if n.endswith(('.xhtml', '.html', '.ncx'))]
        renamed, ids = plain_ids({n: text_of(n) for n in marked})
        for name, text in renamed.items():
            ET.fromstring(text.encode('utf-8'))
            changed[name] = text.encode('utf-8')
        images, stuck = 0, []
        for name in zin.namelist():
            if name.lower().endswith(('.jpg', '.jpeg')) and is_cmyk(zin.read(name)):
                rgb = to_rgb(zin.read(name))
                if rgb:
                    changed[name], images = rgb, images + 1
                else:
                    stuck.append(name)

        temporary = output.with_name(output.name + '.tmp')
        with zipfile.ZipFile(temporary, 'w') as zout:
            items = [i for i in sorted(zin.infolist(), key=lambda i: i.filename != 'mimetype') if i.filename not in empty]
            for item in items:
                data = changed.get(item.filename, zin.read(item.filename))
                if item.filename == 'mimetype':
                    zout.writestr(zipfile.ZipInfo('mimetype', item.date_time), data, zipfile.ZIP_STORED)
                else:
                    zout.writestr(item, data, zipfile.ZIP_DEFLATED)
            for name in added:
                zout.writestr(name, changed[name], zipfile.ZIP_DEFLATED)
    temporary.replace(output)
    print(f'{output}: {totals["refs"]} note reference(s), {totals["notes"]} note(s) normalised, '
          f'{totals["styles"]} empty style element(s) removed' + (f', {pages} printed pages listed' if pages else '')
          + (f', {split_files} long file(s) split' if added else '') + (f', {ids} id(s) made plain' if ids else '') + (f', {images} CMYK image(s) converted to RGB' if images else '')
          + (f', {len(empty)} empty stylesheet(s) removed' if empty else ''))
    for name in stuck:
        print(f'  CMYK image not converted (needs sips or ImageMagick): {name}')


if __name__ == '__main__':
    main()
