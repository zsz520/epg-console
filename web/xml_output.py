"""Escape provider/user text as valid XML 1.0 content and attributes."""
import re
import gzip
import os
import shutil
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

_INVALID = re.compile('[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')


def clean(value):
    return _INVALID.sub('', str(value or ''))


def text(value):
    return escape(clean(value))


def attribute(value):
    # Preserve whitespace exactly through XML attribute normalization.
    return quoteattr(clean(value), {'\n':'&#10;', '\r':'&#13;', '\t':'&#9;'})


def compress_xml(filename):
    """Publish atomically while keeping the real XML name in the GZip header."""
    source = Path(filename)
    target = source.with_name(source.name + '.gz')
    temporary = target.with_name(target.name + '.tmp')
    try:
        with source.open('rb') as src, temporary.open('wb') as raw:
            with gzip.GzipFile(filename=source.name, mode='wb', fileobj=raw, mtime=0) as dst:
                shutil.copyfileobj(src, dst)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return str(target)
