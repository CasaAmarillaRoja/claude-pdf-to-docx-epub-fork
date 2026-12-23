"""Notes printed at the end of the book, shared by scan_to_pdf.py and pdf_to_html.py.

Endnotes restart at 1 in every chapter, so a marker alone ("7") does not say which note it
belongs to, and on a scan a marker may be misread or missed. Markers and notes are two lists
in the same order: align() matches them as wholes, so one misread or missing marker cannot
shift the rest.
"""
from __future__ import annotations

import re

NOTE_NUMBER = re.compile(r'^\s*(?:\[(\d{1,3})\]|(\d{1,3})\s*[.,:)]?)(?:\s+|$)')
# "S. 45", "Ib. p. 4", "l. 12" carry a note on; they are not numbers read as letters
ABBREVIATION = re.compile(r'^\s*(?:I[bds]|[il][bd]|Ss|ss|ll?|S|Z|B|G|[bgq])\s*[.,]\s*(?:\d|p\b|pp\b|S\b)|^\s*(?:I[bd]|i[bd]|Ss|ss|SS|BB|GG|qq|gg)\s*\.')
MONTH = ('january|february|march|april|may|june|july|august|september|october|november|december|'
         'enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre|'
         'januar|jänner|februar|märz|mai|juni|juli|oktober|dezember|'
         'janvier|février|mars|avril|juin|juillet|août|septembre|octobre|novembre|décembre|'
         'gennaio|febbraio|aprile|maggio|giugno|luglio|settembre|ottobre|dicembre')
DATE_OR_ORDINAL = re.compile(rf'^\s*\d{{1,3}}\s*\.?\s*(?:(?:de\s+)?(?:{MONTH})\b|(?:jahrhunderts?|jh|auflage|aufl|kapitel|band)\b)', re.I)
# "3 de cada diez": a note hardly ever starts with a small letter, except these and "oc, 338"
SMALL_START = re.compile(r'^\s*\d{1,3}\s+(?!(?:ibid|ibíd|id|cf|cfr|see|quoted|vgl|siehe|ebd|ver|véase|voir|op|loc|e\.g|i\.e)\b)[a-zà-ÿ]+\b(?![.,])')
LABEL = re.compile(r'^\W*(?:(?:chapter|cap[ií]tulo|chapitre|kapitel|capitolo|cap\.|part[ei]?|teil|book|libro|appendix|ap[eé]ndice|preface|introduction|pr[oó]logo|introducci[oó]n|epilogue|ep[ií]logo|conclusion|conclusi[oó]n)\b|(?:[IVXLC]{1,7}|\d{1,2})\W*$)', re.I)
# what an engine makes of a note number: a speck before it, or a letter of the same shape
MISREAD_NUMBER = re.compile(r'^\s*(?:[^\w\s]{1,2}(\d{1,3})|([A-Za-z§$|!]{1,2}))\s*[.,]\s+')
LOOKALIKE = str.maketrans('lI|!iOoQSs§$ZzBGbgqT', '11111000555522866997')
SKIP_NOTE = 1.0          # a note whose marker was not found
SKIP_UNREAD = 0.5        # a raised shape that reads as nothing: a speck, a quotation mark
SKIP_READ = 1.1          # a raised shape that reads as a number but fits no note
MATCH_UNREAD = 0.6
MATCH_WRONG = 1.0
MATCH_NEAR = 0.45        # one digit lost or misread: "1" for 11, "15" for 13


def match_cost(read: str, number: int) -> float:
    want = str(number)
    if read == want:
        return 0.0
    if not read:
        return MATCH_UNREAD
    if read in want or want in read or (len(read) == len(want) > 1 and sum(a != b for a, b in zip(read, want)) == 1):
        return MATCH_NEAR
    return MATCH_WRONG


def align(read: list[str], numbers: list[int], exact: bool = False) -> list[int | None]:
    """For each marker (its digits as read, or ''), the index of its note, or None for a
    shape that is no marker. Notes left out of the result have no marker. With `exact`, only a
    marker read as the note's own number matches."""
    rows, cols = len(read), len(numbers)
    skip = [SKIP_READ if r else SKIP_UNREAD for r in read]
    cost = [[0.0] * (cols + 1) for _ in range(rows + 1)]
    move = [[''] * (cols + 1) for _ in range(rows + 1)]
    for j in range(1, cols + 1):
        cost[0][j], move[0][j] = j * SKIP_NOTE, 'note'
    for i in range(1, rows + 1):
        cost[i][0], move[i][0] = cost[i - 1][0] + skip[i - 1], 'mark'
        for j in range(1, cols + 1):
            match = match_cost(read[i - 1], numbers[j - 1])
            options = ((cost[i - 1][j - 1] + (match if not exact or match == 0 else 9.0), 'match'),
                       (cost[i - 1][j] + skip[i - 1], 'mark'),
                       (cost[i][j - 1] + SKIP_NOTE, 'note'))
            cost[i][j], move[i][j] = min(options, key=lambda o: o[0])
    result: list[int | None] = [None] * rows
    i, j = rows, cols
    while i or j:
        step = move[i][j]
        if step == 'match':
            i, j = i - 1, j - 1
            result[i] = j
        elif step == 'mark':
            i -= 1
        else:
            j -= 1
    return result


def note_number(text: str) -> int | None:
    """The number that opens a note: "7. ", "7 ", "[7] "."""
    m = NOTE_NUMBER.match(text)
    return int(m[1] or m[2]) if m else None


def misread_number(text: str) -> int | None:
    m = MISREAD_NUMBER.match(text)
    if not m or ABBREVIATION.match(text):
        return None
    digits = m[1] or m[2].translate(LOOKALIKE)
    return int(digits) if digits.isdigit() else None


def parse(lines: list[tuple[str, float]], indent: float) -> list[dict]:
    """Split the notes' pages into groups, one per chapter.

    lines: (text, left edge) of every line in reading order, without running heads.
    A note starts with the next number, or with 1 after a line without a number (the
    chapter's name). A line of a note can also begin with a figure ("3 May 1746", "S. 45"):
    where the same number comes again before the next one, the line that looks most like the
    other notes is the note.
    Returns [{'title': [line indexes], 'notes': [(number, [line indexes])]}]; leftover() names
    the lines that belong to neither.
    """
    numbers = [note_number(text) for text, _ in lines]
    pointed = [bool(re.match(r'^\s*(?:\[\d{1,3}\]|\d{1,3}\s*[.:)])', text)) for text, _ in lines]
    with_point = sum(p for p, n in zip(pointed, numbers) if n is not None) * 2 > sum(n is not None for n in numbers)
    # where the notes' numbers stand: one note can sit a little out of line on a scan
    edges = sorted(left for (_, left), n, p in zip(lines, numbers, pointed) if n is not None and p == with_point)
    usual = edges[len(edges) // 2] if edges else 0.0
    near = indent * .7         # a tilted page moves its lines; a paragraph's indent is a whole one
    groups: list[dict] = []
    current: dict | None = None

    def looks(k: int, column: float) -> float:
        """How much a numbered line looks like the start of a note."""
        ended = k == 0 or bool(re.search(r'[.?!)\]»”’"]\s*$', lines[k - 1][0])) or bool(LABEL.match(lines[k - 1][0]))
        return 2 * (pointed[k] == with_point) + 2 * (min(abs(lines[k][1] - column), abs(lines[k][1] - usual)) <= near) + ended

    def goes_on(k: int, number: int) -> bool:
        """The next number comes before the notes start again at 1."""
        for j in range(k + 1, len(lines)):
            if numbers[j] in (1, number + 1):
                return numbers[j] == number + 1
        return False

    def is_note(k: int, number: int, last: int, column: float) -> bool:
        """No better line for this number, or for one before it, comes before the notes go on."""
        mine = looks(k, column) - (numbers[k] is None)      # its number was made out of letters
        ended = k == 0 or bool(re.search(r'[.?!)\]»”’"]\s*$', lines[k - 1][0]))
        # "… el día / 3 de mayo", "… aus dem / 4. Jahrhundert": the sentence above goes on
        if last and not ended and (DATE_OR_ORDINAL.match(lines[k][0]) or SMALL_START.match(lines[k][0])) or mine < 3 and not goes_on(k, number):
            return False
        for j in range(k + 1, len(lines)):
            n = numbers[j]
            if n is None or n > number + 1 or n <= last:
                if n == 1:
                    break
                continue
            if n == number + 1:
                if looks(j, column) >= looks(k, column):
                    break
                continue
            theirs = looks(j, column)
            if theirs > mine or (n < number and theirs >= mine):
                return False
        return True

    def opens_series(k: int) -> bool:
        """Line k is a note 1: a 2 follows it, not the number the notes above it go on with."""
        if numbers[k] != 1:
            return False
        if not current or not current['notes'] or k and LABEL.match(lines[k - 1][0]) and not re.fullmatch(r'\W*\d+\W*', lines[k - 1][0]):
            return True
        last, column = current['notes'][-1][0], notes_edge()
        if looks(k, column) < 3:
            return False
        for j in range(k + 1, len(lines)):
            if numbers[j] in (1, 2, last + 1) and looks(j, column) >= looks(k, column):
                return numbers[j] != last + 1 or last == 1
        return True

    def notes_edge() -> float:
        """The left edge of the notes of this group."""
        found = sorted(lines[at[0]][1] for _, at in current['notes'])
        return found[len(found) // 2]

    for i, (text, left) in enumerate(lines):
        number = numbers[i]
        last = current['notes'][-1][0] if current and current['notes'] else 0
        column = notes_edge() if last else left
        if number is None and last and misread_number(text) == last + 1 and left <= column + near and is_note(i, last + 1, last, column):
            number = last + 1
        # a chapter's name with its own number ("2 Fields"), right above note 1
        if (number is not None and i + 1 < len(lines) and opens_series(i + 1)
                and (not last or number != last + 1 or abs(left - lines[i + 1][1]) > indent * .5 or pointed[i] != pointed[i + 1])):
            current = dict(title=[i], notes=[])
            groups.append(current)
            continue
        if number is not None and current is not None:
            # the next number, or one or two further on in the numbers' own column: a note
            # whose number was misread keeps its text with the note above it
            if (number == last + 1 or (last and last < number <= last + 3 and left <= column + near)) and is_note(i, number, last, column):
                current['notes'].append((number, [i]))
                continue
        if number == 1 and last > 1 and looks(i, column) >= 4 and opens_series(i):      # a new series without a name
            current = dict(title=[], notes=[(1, [i])])
            groups.append(current)
            continue
        # a chapter's name: the next numbered line right after it is note 1, and this line
        # does not carry on the note above it
        following = next((k for k in range(i + 1, min(i + 4, len(lines))) if numbers[k] is not None), None)
        ended = i == 0 or bool(re.search(r'[.?!)\]»”’"]\s*$', lines[i - 1][0]))
        # a chapter's name can stand anywhere on its line, centred or flush
        named = (LABEL.match(text) and (ended or re.match(r'\W*[^\W\d_]{4,}', text))
                 or ended and len(text.strip()) <= 60 and re.match(r'^\W*[A-ZÀ-ÞŒ\d]', text) and not re.search(r'[.,;:]\W*$', text))
        opens = (following is not None and number is None and opens_series(following)
                 and (named or all(lines[k][1] <= left + indent * .8 for k in range(i, following + 1))
                      and not (last and left > max(column, lines[current['notes'][-1][1][0]][1]) + indent * .8))
                 and not (last and runs_on(lines[i - 1][0], text, following - i)))
        if opens:
            if current is None or current['notes']:
                current = dict(title=[], notes=[])
                groups.append(current)
            current['title'].append(i)
        elif current is None:
            if number == 1:
                current = dict(title=[], notes=[(1, [i])])
                groups.append(current)
        elif last:
            current['notes'][-1][1].append(i)
        else:
            current['title'].append(i)
    return [g for g in groups if g['notes']]


def runs_on(above: str, text: str, lines_left: int) -> bool:
    """A line that carries on the sentence above it, not a chapter's name."""
    if LABEL.match(text):
        return False
    if re.match(r"^\W*[a-zà-ÿ]", text) or re.search(r'[,;:\-–—\u00ad]\s*$', above):
        return True
    return lines_left > 1 and not re.search(r'[.?!)\]»”’"]\s*$', above)      # the line below can be the name


def leftover(groups: list[dict], count: int) -> list[int]:
    """The lines parse() found no place for: an introduction, a list of abbreviations."""
    used = {i for g in groups for i in g['title']} | {i for g in groups for _, at in g['notes'] for i in at}
    return [i for i in range(count) if i not in used]


def missing_numbers(notes: list[tuple[int, list[int]]]) -> list[int]:
    """Numbers a chapter's list of notes jumps over: their text was joined to the note before."""
    have = {number for number, _ in notes}
    return [n for n in range(1, max(have, default=0) + 1) if n not in have]
