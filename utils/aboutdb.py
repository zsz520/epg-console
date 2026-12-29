# -*- coding:utf-8 -*-

##log(msg,level=1),日志写入数据库并打印
def log(msg, level=1):  # 写日志 1正常 2错误
    from django.utils import timezone
    from crawl.source_env import redact
    from web.models import Crawl_log

    msg = redact(msg)
    t = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S") + " "
    m = t + "\t" + str(msg)
    dbinfo = Crawl_log(msg=msg, level=level)
    dbinfo.save()
    print(m)
