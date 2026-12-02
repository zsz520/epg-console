"""Isolated channel/day fetch used by source-level programme concurrency."""
import json
import os
import sys
from pathlib import Path

os.environ.setdefault('DJANGO_SETTINGS_MODULE','epg.docker_settings')
import django
django.setup()
from crawl.crawl import crawl_channel


def main():
    channel_id,run_date,target_date,output=sys.argv[1:5]
    import datetime
    try:
        result=crawl_channel(int(channel_id),datetime.date.fromisoformat(run_date),datetime.date.fromisoformat(target_date))
    except SystemExit as exc:
        result={'success':0,'epgs':[],'msg':f'频道抓取进程异常退出（{exc.code}）。','ban':0,'source':'','worker_error':True}
    except Exception as exc:
        from crawl.source_utils import error_message
        result={'success':0,'epgs':[],'msg':error_message(exc),'ban':0,'source':'','worker_error':True}
    payload={'channel_id':int(channel_id),'target_date':target_date,'result':result}
    Path(output).write_text(json.dumps(payload,ensure_ascii=False,default=str),encoding='utf-8')


if __name__=='__main__':
    main()
