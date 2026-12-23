"""Calibre's own Check Book, without its window: validate_epub.py runs this inside calibre-debug.

  calibre-debug -e calibre_check.py -- book.epub

Prints one line, "CALIBRE " and a JSON list of {level, name, line, text}: what Calibre's
"Check book" lists for the same file, its stylesheet rules (stylelint) included.
"""
import json
import sys

from calibre.ebooks.oeb.polish.check.main import run_checks
from calibre.ebooks.oeb.polish.container import get_container

LEVELS = {0: 'DEBUG', 1: 'INFO', 2: 'WARN', 3: 'ERROR', 4: 'CRITICAL'}

found = run_checks(get_container(sys.argv[-1], tweak_mode=True))
print('CALIBRE ' + json.dumps([dict(level=LEVELS.get(e.level, 'ERROR'), name=e.name or '', line=e.line, text=str(e.msg)) for e in found]))
