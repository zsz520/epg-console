"""Run the original XML generator without fetching remote programmes."""
import gzip
from pathlib import Path
import shutil
import sys

sys.argv = ['main.py']
from crawl.crawl import gen_xml  # noqa: E402
from utils.general import xmlinfo, root_dir  # noqa: E402

for name, info in xmlinfo.items():
    gen_xml(name)
    source = Path(root_dir) / info['basename']
    with source.open('rb') as raw, gzip.open(str(source) + '.gz', 'wb') as packed:
        shutil.copyfileobj(raw, packed)
