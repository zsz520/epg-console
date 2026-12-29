# -*- coding:utf-8 -*-
from .chinese.langconv import Converter
import datetime
from pathlib import Path
import os
import threading

##存储数据的根目录
BASE_DIR = Path(__file__).resolve().parent.parent
root_dir = Path(os.environ.get("EPG_DOWNLOAD_DIR") or (BASE_DIR / "download"))
crawl_info = {
    "max_crawl_days": 2,  # 需要采集几天节目  1为当天，2为今明两天 如果频道为多天一次获取，则不受此限制
    "gen_xml_days": 2,  # 需要生成节目表的天数 1当天 2明天  不能大于need_days,否则出错
    "recrawl_days": 1,  # 需要重新采集几天的节目，1为只重新采集当天节目
}
dirs = {
    "share": str(root_dir),
    "testm3u_dir": str(root_dir / "test.m3u"),  # 生成用于测试的m3u的目录
}
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
    " AppleWebKit/537.36 (KHTML, like Gecko)"
    " Chrome/99.0.4844.82 Safari/537.36"
}

# 生成数据时(不)生成此类别信息
in_exclude_channel = {
    "xml": [],
    "include_xml": [],
}
xmlinfo = {
    "all": {"basename": "all.xml", "sortname": "all"},
    "yangwei": {"basename": "cc.xml", "sortname": ["央视", "卫视"]},
    "difang": {
        "basename": "difang.xml",
        "sortname": ["数字付费", "辽宁", "山东", "湖北", "四川"],
    },
    "oversea": {"basename": "gat.xml", "sortname": ["香港", "台湾", "海外"]},
}


# 繁体转简体。Converter 会保存状态，每个请求线程持有独立实例。
_converter_state = threading.local()


def cht_to_chs(line):
    converter = getattr(_converter_state, "converter", None)
    if converter is None:
        converter = Converter("zh-hans")
        _converter_state.converter = converter
    return converter.convert(line)


def noepg(need_date):
    hours_epg = []
    tz = " +0800"
    for x in range(24):
        start = datetime.datetime.combine(need_date, datetime.time(x, 0, 0))
        end = (
            datetime.datetime.combine(need_date, datetime.time(x + 1, 0, 0))
            if x < 23
            else datetime.datetime.combine(need_date, datetime.time(23, 59, 59))
        )
        starttime_str = start.strftime("%Y%m%d%H%M%S") + tz
        endtime_str = end.strftime("%Y%m%d%H%M%S") + tz
        hour_epg = (
            f'  <programme channel="9999" start="{starttime_str}" '
            f'stop="{endtime_str}">\n'
            '    <title lang="zh">精彩节目-暂未提供节目预告信息</title>\n'
            '  </programme>\n'
        )
        hours_epg.append(hour_epg)
    xmlepg = "".join(hours_epg)
    return xmlepg
