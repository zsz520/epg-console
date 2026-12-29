"""Isolated per-source fetch; the parent applies an execution timeout."""
import json
import os
import sys
import time
from pathlib import Path
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'epg.docker_settings')
import django
django.setup()
from crawl.spiders import epg_source, refresh_sources

if __name__ == '__main__':
    source = sys.argv[1]
    started = time.monotonic()
    print(f'正在获取来源：{source}', flush=True)
    try:
        refresh_sources()
        rows = epg_source[source]()
        if not isinstance(rows,list) or not rows:
            raise ValueError('来源返回空列表，原有目录保持不变。')
        result = {'source': source, 'status': 'fetched', 'rows': rows,
                  'total': len(rows), 'elapsed': time.monotonic()-started}
    except Exception as exc:
        from crawl.source_utils import error_message
        result={'source':source,'status':'failed','error':error_message(exc)}
        if len(sys.argv)>2:
            Path(sys.argv[2]).write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
        print(result['error'],flush=True)
        sys.exit(1)
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    print('RESULT_JSON=' + json.dumps(result, ensure_ascii=False), flush=True)
