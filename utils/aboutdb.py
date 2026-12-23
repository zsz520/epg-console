# -*- coding:utf-8 -*-
import os
import time
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "epg.settings")
django.setup()
from web.models import Crawl_log


##log(msg,level=1),日志写入数据库并打印
def log(msg, level=1):  # 写日志 1正常 2错误
    from crawl.source_env import redact
    msg = redact(msg)
    t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()) + " "
    m = t + "\t" + str(msg)
    dbinfo = Crawl_log(msg=msg, level=level)
    dbinfo.save()
    print(m)
