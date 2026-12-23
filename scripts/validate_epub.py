#!/usr/bin/env python3
"""Structural, link and footnote audit of an EPUB 3 (complements epubcheck).

epubcheck accepts EPUBs whose notes do not work: unlinked superscripts,
notes without a way back, note numbers leaking into the table of contents,
duplicated numbering.  This script checks those things, plus the package
rules the skill relies on.  With --source it also compares the note labels
and the text with the reconstructed HTML.  Where Calibre is installed, its own
"Check book" runs too, and whatever it would show counts here; without it, this
script looks for the faults of that list that a conversion can cause.
references/calibre-checks.md explains every message Calibre has.

Exit status: 0 when no ERROR was found, 1 otherwise.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urldefrag
import xml.etree.ElementTree as ET

from polish_epub import VALID_ID, is_cmyk

XHTML = 'http://www.w3.org/1999/xhtml'
OPS = 'http://www.idpf.org/2007/ops'
OPF = 'http://www.idpf.org/2007/opf'
DC = 'http://purl.org/dc/elements/1.1/'
EPUB_TYPE = f'{{{OPS}}}type'
NOTE_TYPES = {'footnote', 'endnote', 'rearnote'}
NOTE_ROLES = {'doc-footnote', 'doc-endnote'}
# A note marker: digits or note symbols, optionally bracketed ("[12]").
# Single letters are not markers: Spanish ordinals are written 1.<sup>a</sup>.
MARKER = re.compile(r'^\s*[\[(]?(\d{1,4}|[*†‡§¶#]+)[\])]?\s*$')
WORD = re.compile(r'\w+', re.UNICODE)
BLOCKS = {'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'blockquote', 'figcaption',
          'caption', 'aside', 'section', 'td', 'th', 'br', 'dt', 'dd', 'figure', 'body'}

# not words of the page: the annotation is the TeX that Pandoc puts beside a formula
SILENT = {'script', 'style', 'title', 'annotation', 'annotation-xml'}


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.facts: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def fact(self, message: str) -> None:
        self.facts.append(message)

    def show(self, limit: int) -> None:
        for fact in self.facts:
            print(f'  {fact}')
        for kind, items in (('ERROR', self.errors), ('WARNING', self.warnings)):
            counts = collections.Counter(item.split(':', 1)[0] for item in items)
            shown = collections.Counter()
            for item in items:
                key = item.split(':', 1)[0]
                shown[key] += 1
                if shown[key] <= limit:
                    print(f'{kind}: {item}')
                elif shown[key] == limit + 1:
                    print(f'{kind}: {key}: ... {counts[key] - limit} more')
        print(f'{len(self.errors)} error(s), {len(self.warnings)} warning(s)')


def local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1]


def text_of(element: ET.Element) -> str:
    return re.sub(r'\s+', ' ', ''.join(element.itertext())).strip()


def classes(element: ET.Element) -> set[str]:
    return set((element.get('class') or '').split())


def is_note(element: ET.Element) -> bool:
    return bool(set((element.get(EPUB_TYPE) or '').split()) & NOTE_TYPES
                or element.get('role') in NOTE_ROLES)


def is_noteref(element: ET.Element) -> bool:
    return (local(element.tag) == 'a'
            and ('noteref' in (element.get(EPUB_TYPE) or '').split()
                 or element.get('role') == 'doc-noteref'))


class SourceText(HTMLParser):
    """Body text, note text and noteref labels of the reconstructed HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.body: list[str] = []
        self.notes: list[str] = []
        self.labels: list[str] = []
        self._aside = 0
        self._ref: list[str] | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in SILENT:
            self._skip += 1
        elif tag == 'aside':
            self._aside += 1
        elif tag == 'a' and attrs.get('epub:type') == 'noteref':
            self._ref = []
        elif tag == 'br':
            self.handle_data(' ')

    def handle_endtag(self, tag):
        if tag in SILENT and self._skip:
            self._skip -= 1
        elif tag == 'aside' and self._aside:
            self._aside -= 1
        elif tag == 'a' and self._ref is not None:
            self.labels.append(''.join(self._ref).strip())
            self._ref = None
        if tag in BLOCKS:
            self.handle_data(' ')

    def handle_data(self, data):
        if self._skip:
            return
        if self._ref is not None:
            self._ref.append(data)
            return
        (self.notes if self._aside else self.body).append(data)


def words(text: str) -> collections.Counter:
    return collections.Counter(w.lower() for w in WORD.findall(text))


def describe_diff(name: str, expected: collections.Counter, actual: collections.Counter, report: Report) -> None:
    missing = expected - actual
    extra = actual - expected
    total = sum(expected.values()) or 1
    lost = sum(missing.values())
    added = sum(extra.values())
    report.fact(f'{name}: {total} source words, {lost} missing, {added} extra '
                f'({100 * (1 - lost / total):.2f}% of source words present)')
    if lost or added:
        report.fact('    ' + '; '.join(part for part in (
            'missing ' + ', '.join(f'{w}×{n}' for w, n in missing.most_common(8)) if lost else '',
            'extra ' + ', '.join(f'{w}×{n}' for w, n in extra.most_common(8)) if added else '') if part))
    if lost / total > 0.002:
        report.error(f'text-missing: {name}: words missing from the EPUB, e.g. '
                     + ', '.join(f'{w}×{n}' for w, n in missing.most_common(12)))
    if added / total > 0.002:
        report.error(f'text-extra: {name}: words not in the source (running heads? page numbers?), e.g. '
                     + ', '.join(f'{w}×{n}' for w, n in extra.most_common(12)))


def check_package(zf: zipfile.ZipFile, report: Report):
    infos = zf.infolist()
    if not infos or infos[0].filename != 'mimetype':
        report.error('package: mimetype is not the first ZIP entry')
    else:
        first = infos[0]
        if first.compress_type != zipfile.ZIP_STORED:
            report.error('package: mimetype is compressed')
        if first.extra:
            report.warn('package: mimetype entry has an extra field')
        if zf.read('mimetype') != b'application/epub+zip':
            report.error('package: mimetype content is not exactly application/epub+zip')
    bad = zf.testzip()
    if bad:
        report.error(f'package: corrupt ZIP member {bad}')

    names = set(zf.namelist())
    try:
        container = ET.fromstring(zf.read('META-INF/container.xml'))
        opf_path = container.find('.//{*}rootfile').get('full-path')
        opf = ET.fromstring(zf.read(opf_path))
    except (KeyError, ET.ParseError, AttributeError) as error:
        report.error(f'package: cannot read container/OPF ({error})')
        return None
    base = posixpath.dirname(opf_path)
    metadata = opf.find(f'{{{OPF}}}metadata')
    for field in ('title', 'identifier', 'language'):
        if metadata is None or metadata.find(f'{{{DC}}}{field}') is None:
            report.error(f'metadata: dc:{field} is missing')
    if metadata is not None and not any(m.get('property') == 'dcterms:modified'
                                        for m in metadata.findall(f'{{{OPF}}}meta')):
        report.error('metadata: dcterms:modified is missing')
    language = metadata.find(f'{{{DC}}}language') if metadata is not None else None

    manifest = {}
    for item in opf.iter(f'{{{OPF}}}item'):
        href = posixpath.normpath(posixpath.join(base, unquote(item.get('href', ''))))
        manifest[item.get('id')] = (href, item.get('media-type', ''), set((item.get('properties') or '').split()))
        if href not in names:
            report.error(f'manifest: {href} is listed but missing from the ZIP')
    spine = []
    for ref in opf.iter(f'{{{OPF}}}itemref'):
        entry = manifest.get(ref.get('idref'))
        if entry is None:
            report.error(f'spine: itemref {ref.get("idref")} is not in the manifest')
        else:
            spine.append(entry[0])
    navs = [h for h, _, p in manifest.values() if 'nav' in p]
    if len(navs) != 1:
        report.error(f'package: expected exactly one nav document, found {len(navs)}')
    covers = [h for h, mt, p in manifest.values() if 'cover-image' in p]
    if not covers:
        report.warn('package: no manifest item has properties="cover-image"')
    report.fact(f'OPF {opf_path}: {len(manifest)} manifest items, {len(spine)} spine items, '
                f'language {language.text if language is not None else "?"}')
    return opf_path, manifest, spine, navs[0] if navs else None


CALIBRE = '/Applications/calibre.app/Contents/MacOS/calibre-debug'


def specificity(selector: str) -> tuple[int, int, int]:
    text = re.sub(r':not\(([^)]*)\)|:is\(([^)]*)\)', lambda m: ' ' + (m[1] or m[2] or ''), selector)
    elements = len(re.findall(r'::[\w-]+', text))
    text = re.sub(r'::[\w-]+', '', text)
    ids = len(re.findall(r'#[\w-]+', text))
    classes = len(re.findall(r'\.[\w-]+|\[[^\]]*\]|:[\w-]+(?:\([^)]*\))?', text))
    text = re.sub(r'#[\w-]+|\.[\w-]+|\[[^\]]*\]|:[\w-]+(?:\([^)]*\))?', ' ', text)
    return ids, classes, elements + len(re.findall(r'[A-Za-z][\w-]*', text))


def css_order(css: str) -> list[tuple[int, str]]:
    """(line, message) for each selector that follows a more specific one for the same element, and
    for each selector written twice: what Calibre reports as no-descending-specificity and
    no-duplicate-selectors."""
    css = re.sub(r'/\*.*?\*/', lambda m: re.sub(r'[^\n]', ' ', m[0]), css, flags=re.S)
    found: list[tuple[int, str]] = []
    seen: dict[tuple, list[tuple[str, tuple]]] = collections.defaultdict(list)
    lists: set[tuple] = set()
    context: list[str] = []
    start = 0
    for m in re.finditer(r'[{};]', css):
        prelude = css[start:m.start()]
        first = start + len(prelude) - len(prelude.lstrip())
        start = m.end()
        if m[0] == '}':
            if context:
                context.pop()
            continue
        if m[0] == ';':
            continue
        name = ' '.join(prelude.split())
        inside = tuple(context)
        context.append(f'{name} {first}' if name.startswith('@media') else name)       # each block is its own
        if name.startswith('@') or any(c.startswith(('@font-face', '@page', '@keyframes')) for c in inside):
            continue
        parts = [' '.join(p.split()) for p in re.split(r',(?![^(\[]*[)\]])', prelude)]
        key = (inside, tuple(sorted(parts)))
        line = css.count('\n', 0, first) + 1
        if key in lists:
            found.append((line, f'selector "{", ".join(parts)}" is written twice'))
        lists.add(key)
        offset = first
        for raw, selector in zip(re.split(r',(?![^(\[]*[)\]])', prelude), parts):
            offset = css.index(raw.strip(), offset) if raw.strip() else offset
            last = re.split(r'\s*[>+~]\s*|\s+', selector)[-1]
            last = re.sub(r'(?<!:):(?!:)[\w-]+(?:\([^)]*\))?', '', last)
            weight = specificity(selector)
            for other, heavier in seen[(inside, last)]:
                if heavier > weight:
                    found.append((css.count('\n', 0, offset) + 1, f'selector "{selector}" must come before the more specific "{other}"'))
            seen[(inside, last)].append((selector, weight))
    return found


CALIBRE_LIMIT = 260 * 1024      # a longer text file fails in some older readers
SIGNATURES = {'image/jpeg': (b'\xff\xd8',), 'image/png': (b'\x89PNG\r\n\x1a\n',), 'image/gif': (b'GIF8',), 'image/webp': (b'RIFF',)}


def own_checks(zf: zipfile.ZipFile, opf_path: str, manifest: dict, spine: list[str], nav: str | None,
               documents: dict[str, ET.Element], report: Report) -> None:
    """The faults on Calibre's list that a conversion can cause, for a computer without Calibre."""
    names = {n for n in zf.namelist() if not n.endswith('/')}
    listed = {href for href, _, _ in manifest.values()}
    used = set(spine) | {nav} | {h for h, mt, p in manifest.values() if 'cover-image' in p or mt == 'application/x-dtbncx+xml'}
    for href, media_type, _ in manifest.values():
        if href not in names:
            continue
        data = zf.read(href)
        if media_type == 'text/css':
            css = re.sub(r'/\*.*?\*/', lambda m: re.sub(r'[^\n]', ' ', m[0]), data.decode('utf-8', 'replace'), flags=re.S)
            used |= {posixpath.normpath(posixpath.join(posixpath.dirname(href), unquote(u)))
                     for u in re.findall(r'url\(\s*["\']?([^"\')]+)', css)}
            if not css.strip():
                report.error(f'css: {href} is empty')
            bare = re.sub(r'"[^"\n]*"|\'[^\'\n]*\'', '', css)
            if bare.count('{') != bare.count('}'):
                report.error(f'css: {href} has {bare.count("{")} opening and {bare.count("}")} closing braces')
            for line, message in css_order(data.decode('utf-8', 'replace')):
                report.error(f'css: {message} [{href}:{line}]')
        elif media_type in SIGNATURES:
            if not data.startswith(SIGNATURES[media_type]):
                report.error(f'image: {href} is damaged or is not {media_type}')
            elif is_cmyk(data):
                report.warn(f'image: {href} is in CMYK, the printer\'s colours; convert it to RGB')
        elif not data.strip():
            report.error(f'package: {href} is empty')

    for doc, tree in documents.items():
        counts = collections.Counter(el.get('id') for el in tree.iter() if el.get('id') is not None)
        for ident, count in counts.items():
            if count > 1:
                report.error(f'id: {doc}: "{ident}" is used {count} times')
            if not VALID_ID.fullmatch(ident):
                report.warn(f'id: {doc}: "{ident}" may hold only letters without accents, digits and - _ : .')
        body = tree.find(f'{{{XHTML}}}body')
        if body is not None and ((body.text or '').strip() or any((c.tail or '').strip() for c in body)):
            report.error(f'text: {doc}: words directly in <body>, outside any paragraph')
        for el in tree.iter():
            for key in ('href', 'src', '{http://www.w3.org/1999/xlink}href'):
                link = el.get(key)
                if link is None:
                    continue
                if not link.strip():
                    report.warn(f'link: {doc}: a link leads nowhere ({key}="")')
                elif re.match(r'(?:file:|/|[A-Za-z]:\\)', link):
                    report.warn(f'link: {doc}: {link} is a place on one computer')
                elif not re.match(r'[a-z][a-z0-9+.-]*:', link):
                    path = unquote(urldefrag(link)[0])
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(doc), path)) if path else doc
                    used.add(target)
                    if local(el.tag) == 'a' and target in names and target not in documents:
                        report.warn(f'link: {doc}: {link} does not lead to a text file')

    for name in sorted(names):
        if re.search(r'[^A-Za-z0-9_./-]', name):
            report.warn(f'package: the file name {name} has accents, spaces or signs')
        if name in listed:
            if name not in used:
                report.warn(f'package: nothing in the book uses {name}')
        elif name not in ('mimetype', opf_path) and not name.startswith('META-INF/'):
            report.warn(f'package: {name} is not in the manifest')
    opf = ET.fromstring(zf.read(opf_path))
    for ref in opf.iter(f'{{{OPF}}}itemref'):
        if ref.get('linear') == 'no':
            report.warn(f'spine: {ref.get("idref")} is marked linear="no"; readers treat that differently')
    for ident, count in collections.Counter(i.get('id') for i in opf.iter() if i.get('id')).items():
        if count > 1:
            report.error(f'id: {opf_path}: "{ident}" is used {count} times')


def calibre_check(epub: Path, program: str) -> list[dict] | None:
    """What Calibre's own Check Book lists for this file; None when it gives no answer."""
    with tempfile.TemporaryDirectory() as folder:       # never the user's own Calibre settings
        env = dict(os.environ, CALIBRE_CONFIG_DIRECTORY=folder, CALIBRE_TEMP_DIR=folder, QT_QPA_PLATFORM='offscreen')
        for _ in range(2):      # its browser engine now and then fails to start
            try:
                result = subprocess.run([program, '-e', str(Path(__file__).with_name('calibre_check.py')), '--', str(epub.resolve())],
                                        capture_output=True, text=True, errors='replace', timeout=120, env=env)
            except (subprocess.TimeoutExpired, OSError):
                continue
            answer = next((l for l in result.stdout.splitlines() if l.startswith('CALIBRE ')), None)
            if answer:
                return json.loads(answer[8:])
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--epub', required=True, type=Path)
    parser.add_argument('--source', type=Path, help='reconstructed book HTML to compare against')
    parser.add_argument('--epubcheck', default='auto',
                        help='"auto" (run epubcheck if installed), "none", or the path to epubcheck.jar')
    parser.add_argument('--calibre', default='auto',
                        help='"auto" (run Calibre\'s Check Book if installed), "none", or the path to calibre-debug')
    parser.add_argument('--limit', type=int, default=8, help='messages shown per category')
    args = parser.parse_args()

    report = Report()
    zf = zipfile.ZipFile(args.epub)
    package = check_package(zf, report)
    if package is None:
        report.show(args.limit)
        sys.exit(1)
    opf_path, manifest, spine, nav = package
    names = set(zf.namelist())

    documents: dict[str, ET.Element] = {}
    for href, media_type, _ in manifest.values():
        if href not in names:
            continue
        data = zf.read(href)
        if media_type in {'application/xhtml+xml', 'image/svg+xml', 'application/x-dtbncx+xml'} \
                or href.endswith(('.xhtml', '.xml', '.ncx', '.opf')):
            try:
                tree = ET.fromstring(data)
            except ET.ParseError as error:
                report.error(f'xml: {href} is not well-formed ({error})')
                continue
            if media_type == 'application/xhtml+xml':
                documents[href] = tree
        if media_type == 'text/css' and re.search(rb'(?<![\w.-])hanging-indent\s*:', data):
            report.error(f'css: {href} uses the non-standard hanging-indent property')

    ids = {href: {el.get('id'): el for el in tree.iter() if el.get('id')} for href, tree in documents.items()}
    parents = {href: {c: p for p in tree.iter() for c in p} for href, tree in documents.items()}

    def resolve(doc: str, href: str):
        target, fragment = urldefrag(href)
        target_doc = posixpath.normpath(posixpath.join(posixpath.dirname(doc), unquote(target))) if target else doc
        return target_doc, fragment

    link_targets = set()
    for doc, tree in documents.items():
        for a in tree.iter(f'{{{XHTML}}}a'):
            if a.get('href') and not re.match(r'^[a-z][a-z0-9+.-]*:', a.get('href')):
                link_targets.add(resolve(doc, a.get('href')))

    # notes stand together at the end of the book, where the reader can also see them on the page
    with_refs = [d for d in spine if d in documents and any(is_noteref(a) and resolve(d, a.get('href') or '')[0] != d
                                                            for a in documents[d].iter(f'{{{XHTML}}}a'))]
    for doc in spine:
        if doc not in documents:
            continue
        own = [e for e in documents[doc].iter() if is_note(e)]
        if not own:
            continue
        loose = 0
        for element in own:
            node = element
            while node is not None and 'endnotes' not in (node.get(EPUB_TYPE) or '').split():
                node = parents[doc].get(node)
            loose += node is None
        if loose or with_refs and spine.index(doc) < spine.index(with_refs[-1]):
            report.error(f'notes-place: {doc} holds {loose or len(own)} note(s) of its own; all the notes belong in one '
                         'section at the end of the book (polish_epub.py puts them there)')
        hidden = sum(local(e.tag) == 'aside' for e in own)
        if hidden:
            report.error(f'notes-hidden: {doc}: {hidden} note(s) in <aside>, which Apple Books shows in the pop-up only and '
                         'leaves out of the page; use <div epub:type="footnote">')

    # the chapter names over the notes are copies of the headings of the book, word for word
    def spelt(element: ET.Element) -> str:
        if local(element.tag) in SILENT or is_noteref(element):
            return ''
        return (element.get('alt') or '') + (element.text or '') + ''.join(spelt(c) + (c.tail or '') for c in element)

    letters = lambda element: re.sub(r'[\W_]+', '', spelt(element)).casefold()
    headings, copies = set(), []
    for doc in spine:
        for element in documents[doc].iter() if doc in documents else ():
            if re.fullmatch(r'h[1-6]', local(element.tag)):
                if 'notes-heading' not in classes(element):
                    headings.add(letters(element))
                elif local(element.tag) != 'h1':
                    copies.append((doc, element))
    for doc, element in copies:
        if letters(element) not in headings:
            report.error(f'notes-heading: {doc}: "{text_of(element)}" is not a heading of the book')

    incoming = collections.Counter()
    note_count = ref_count = 0
    epub_labels: list[str] = []
    for doc in spine:
        tree = documents.get(doc)
        if tree is None:
            continue
        html_el = tree
        if not (html_el.get('lang') or html_el.get('{http://www.w3.org/XML/1998/namespace}lang')):
            report.warn(f'lang: {doc} has no lang/xml:lang on <html>')
        for style in tree.iter(f'{{{XHTML}}}style'):
            if not (style.text or '').strip():
                report.error(f'style: {doc} contains an empty <style> element')
        if doc != nav and not any(l.get('rel') == 'stylesheet' for l in tree.iter(f'{{{XHTML}}}link')):
            report.warn(f'css: {doc} links no stylesheet')

        for a in tree.iter(f'{{{XHTML}}}a'):
            href = a.get('href')
            if not href or re.match(r'^[a-z][a-z0-9+.-]*:', href):
                continue
            target_doc, fragment = resolve(doc, href)
            if target_doc not in names:
                report.error(f'link: {doc}: {href} points to a missing file')
                continue
            if fragment and target_doc in ids and fragment not in ids[target_doc]:
                report.error(f'link: {doc}: {href} points to a missing id')
                continue
            if not is_noteref(a):
                sup = a.find(f'.//{{{XHTML}}}sup')
                if sup is not None and MARKER.match(text_of(sup)) and doc != nav:
                    report.error(f'noteref-semantics: {doc}: link "{text_of(a)}" to {href} looks like a note '
                                 'reference but lacks epub:type="noteref" (no pop-up in Apple Books, Kobo, Thorium)')
                continue
            ref_count += 1
            label = text_of(a)
            epub_labels.append(label)
            target = ids.get(target_doc, {}).get(fragment)
            note = target
            while note is not None and not is_note(note):
                note = parents[target_doc].get(note)
            if note is None:
                report.error(f'noteref: {doc}: {href} does not point into an epub:type footnote/endnote')
                continue
            incoming[(target_doc, note.get('id'))] += 1
            backs = [b for b in note.iter(f'{{{XHTML}}}a') if b.get('href')]
            back_ok = False
            for back in backs:
                back_doc, back_fragment = resolve(target_doc, back.get('href'))
                if back_doc == doc and a.get('id') and back_fragment == a.get('id'):
                    back_ok = True
                    if text_of(back) != label:
                        report.warn(f'label: {doc}: reference "{label}" but its note is labelled "{text_of(back)}"')
                    break
            if not back_ok:
                report.error(f'backlink: {doc}: note {target_doc}#{fragment} has no link back to its reference')
            if a.find(f'{{{XHTML}}}sup') is None and 'footnote-ref' not in classes(a):
                report.warn(f'noteref: {doc}: reference "{label}" is not superscript')

        for element in tree.iter():
            if is_note(element) and element.get('id'):
                note_count += 1
                if not incoming[(doc, element.get('id'))]:
                    report.error(f'orphan-note: {doc}#{element.get("id")} has no incoming note reference')

        doc_parents = parents[doc]
        for sup in tree.iter(f'{{{XHTML}}}sup'):
            if not MARKER.match(text_of(sup)):
                continue
            node, accounted = sup, False
            while node is not None:
                # linked, inside a note (its label), or marked as a real superscript
                if (local(node.tag) == 'a' or is_note(node) or 'not-a-note' in classes(node)
                        or (local(node.tag) not in ('section', 'body', 'html') and node.get('id') and (doc, node.get('id')) in link_targets)):
                    accounted = True
                    break
                node = doc_parents.get(node)
            if not accounted:
                report.error(f'bare-sup: {doc}: superscript "{text_of(sup)}" is not a linked note reference '
                             '(if it is a siglum or exponent, wrap it in <span class="not-a-note">)')

    if nav and nav in documents:
        for a in documents[nav].iter(f'{{{XHTML}}}a'):
            if a.find(f'.//{{{XHTML}}}sup') is not None or is_noteref(a):
                report.error(f'toc: navigation entry "{text_of(a)}" contains a note marker')
    if 'toc.ncx' in ' '.join(names):
        for name in names:
            if name.endswith('.ncx'):
                ncx = ET.fromstring(zf.read(name))
                for label in ncx.iter('{http://www.daisy.org/z3986/2005/ncx/}text'):
                    if re.search(r'[a-záéíóúñ]\d+$', (label.text or '').strip()):
                        report.warn(f'toc: NCX label "{label.text}" ends in a digit glued to a word (note marker?)')

    for href, media_type, _ in manifest.values():
        if media_type.startswith('image/') and href not in names:
            report.error(f'image: {href} is missing')
    for doc, tree in documents.items():
        for img in tree.iter(f'{{{XHTML}}}img'):
            target, _ = resolve(doc, img.get('src', ''))
            if target not in names:
                report.error(f'image: {doc}: <img src="{img.get("src")}"> is missing')
            if img.get('alt') is None:
                report.warn(f'image: {doc}: <img src="{img.get("src")}"> has no alt attribute')

    report.fact(f'{ref_count} note reference(s), {note_count} note(s)')

    if args.source:
        source = SourceText()
        source.feed(args.source.read_text(encoding='utf-8'))
        if source.labels != epub_labels:
            report.error(f'source-notes: the source has {len(source.labels)} note reference(s), '
                         f'the EPUB {len(epub_labels)}; first difference at position '
                         f'{next((i for i, (x, y) in enumerate(zip(source.labels, epub_labels)) if x != y), min(len(source.labels), len(epub_labels)))}')
        body_words, note_words = collections.Counter(), collections.Counter()
        for doc in spine:
            tree = documents.get(doc)
            if tree is None or doc == nav or re.search(r'(title_?page|cover)\.x?html$', doc):
                continue
            body = tree.find(f'{{{XHTML}}}body')
            notes_text, main_text = [], []

            def walk(element: ET.Element, in_note: bool) -> None:
                here = in_note or is_note(element)
                bucket = notes_text if here else main_text
                if is_noteref(element) or classes(element) & {'footnote-back', 'notes-heading'}:
                    return  # labels are compared separately; the headings of the notes are not in the source
                if local(element.tag) in SILENT:
                    return
                bucket.append(element.text or '')
                for child_element in element:
                    walk(child_element, here)
                    bucket.append(child_element.tail or '')
                if local(element.tag) in BLOCKS:
                    bucket.append(' ')

            walk(body, False)
            # inline elements do not break words ("P<span>anoptes</span>"); blocks add a space
            body_words += words(''.join(main_text))
            note_words += words(''.join(notes_text))
        describe_diff('body text', words(''.join(source.body)), body_words, report)
        describe_diff('note text', words(''.join(source.notes)), note_words, report)

    if args.epubcheck != 'none':
        command = None
        if args.epubcheck == 'auto':
            if shutil.which('epubcheck'):
                command = ['epubcheck']
        else:
            command = ['java', '-jar', args.epubcheck]
        if command:
            result = subprocess.run(command + [str(args.epub)], capture_output=True, text=True)
            summary = [l for l in (result.stdout + result.stderr).splitlines() if l.startswith(('ERROR', 'FATAL', 'Messages'))]
            for line in summary[:args.limit]:
                (report.error if line.startswith(('ERROR', 'FATAL')) else report.fact)(f'epubcheck: {line}')
        else:
            report.fact('epubcheck: not run (not installed)')

    program = (shutil.which('calibre-debug') or (CALIBRE if Path(CALIBRE).exists() else None)) if args.calibre == 'auto' else args.calibre
    listed = calibre_check(args.epub, program) if program and program != 'none' else None
    for item in listed or []:
        if item['level'] == 'INFO' and 'too large' in item['text'].lower():
            continue        # reported below, with what to do
        show = {'ERROR': report.error, 'CRITICAL': report.error, 'WARN': report.warn}.get(item['level'], report.fact)
        show(f"calibre: {item['text']} [{item['name']}:{item['line']}]")
    if listed is not None:
        report.fact(f'calibre Check Book: {len(listed)} message(s)')
    else:
        report.fact('calibre Check Book: not run' + ('' if args.calibre == 'none' else ' (gave no answer)' if program else ' (not installed)')
                    + '; its commonest faults were looked for by this script')
        own_checks(zf, opf_path, manifest, spine, nav, documents, report)
    for doc in documents:
        size = zf.getinfo(doc).file_size
        if size > CALIBRE_LIMIT:
            report.warn(f'size: {doc} is {size // 1024} KB, over the {CALIBRE_LIMIT // 1024} KB some readers can open; '
                        'polish_epub.py splits long files, so look at why this one stayed whole')

    print(f'EPUB: {args.epub}')
    report.show(args.limit)
    sys.exit(1 if report.errors else 0)


if __name__ == '__main__':
    main()
