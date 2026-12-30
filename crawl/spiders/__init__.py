"""Uniform lazy adapters for built-in and /data/sources single-file providers."""
from functools import partial
from crawl import source_registry

epg_funcs = {}
epg_source = {}
SOURCE_ERRORS = []


def _source_name(identifier):
    try:
        sources,_=source_registry.registry()
        source=sources.get(identifier)
        return getattr(source,'name',None) or str(identifier or '来源')
    except Exception:
        return str(identifier or '来源')


def refresh_sources():
    """Populate adapters from the current registry without freezing test patches."""
    sources, errors = source_registry.registry()
    SOURCE_ERRORS[:] = errors
    for key, source in sources.items():
        epg_funcs.setdefault(key, partial(source_registry.invoke, source, 'epg'))
        if source.channels:
            epg_source.setdefault(
                key,
                partial(source_registry.invoke, source, 'channels'),
            )
    return sources


refresh_sources()


def _future_unpublished(day, result):
    import datetime
    from django.utils import timezone
    target = day.date() if isinstance(day, datetime.datetime) else day
    if target <= timezone.localdate():
        return False
    from web.empty_channels import is_future_unpublished_result
    return is_future_unpublished_result(result)


def epg_func(channel,id,dt,func_arg=0,source=0):
    import time
    from crawl.source_utils import normalize_source_error
    from web.observability import observe
    refresh_sources()
    started=time.monotonic()
    identifier=source or channel.source
    context=f'{getattr(channel,"name","频道")} · {dt}'
    try:
        if identifier not in epg_funcs: raise ValueError('来源未注册，请检查来源文件并重启 web/crawler')
        result=epg_funcs[identifier](channel,id,dt)
        if not isinstance(result,dict) or not isinstance(result.get('epgs',[]),list):
            raise ValueError('来源返回的数据格式无效')
        result.setdefault('epgs',[]);result.setdefault('msg','');result.setdefault('ban',0)
        result.setdefault('last_program_date',dt)
        result['source']=identifier
        source_name=_source_name(identifier)
        if result.get('ban'):
            result['msg']=normalize_source_error(
                source_name,result.get('msg'),'请求被来源拒绝，保留原数据。',
            )
            observe(identifier,'epg',False,result.get('msg'),elapsed=time.monotonic()-started,context=context,category=result.get('error_category'))
            return {**result,'success':0,'epgs':[]}
        if result.get('success') == 0 and result['epgs']:
            raise ValueError(result.get('msg') or '来源标记抓取失败，保留原数据。')
        from web.programmes import prepare, validate_programme_titles
        rows=prepare(result['epgs'],strict=True)
        if any(str(row.get('channel_id'))!=str(channel.pk) for row in rows):
            raise ValueError('节目所属频道不符。')
        import datetime
        from django.utils import timezone
        day=dt.date() if isinstance(dt,datetime.datetime) else dt
        midnight=timezone.make_aware(datetime.datetime.combine(day,datetime.time.min))
        requested_rows=[
            row for row in rows
            if row['program_date']==day or
            (row['starttime']<midnight and row['endtime'] and row['endtime']>midnight)
        ]
        if rows and not requested_rows:
            raise ValueError('来源未返回请求日期的真实节目。')
        validate_programme_titles(requested_rows, channel=channel)
        result['epgs']=rows
        result['success']=int(bool(result['epgs']))
        if result['success']==0:
            result['msg']=normalize_source_error(
                source_name,result.get('msg'),
                '没有返回请求日期的节目，保留原数据。',
            )
            if _future_unpublished(dt,result):
                return result
        observe(identifier,'epg',result['success'],result.get('msg') or (f'获取 {len(rows)} 条节目。' if rows else '来源未返回节目。'),elapsed=time.monotonic()-started,context=context,category=result.get('error_category'))
        return result
    except Exception as exc:
        error_text=normalize_source_error(_source_name(identifier),exc)
        result={'success':0,'epgs':[],'msg':error_text,'ban':0,'last_program_date':dt}
        if getattr(exc,'placeholder_schedule',False):
            result['placeholder_schedule']=True
        if not _future_unpublished(dt,result):
            observe(identifier,'epg',False,error_text,elapsed=time.monotonic()-started,context=context,error=exc,category=getattr(exc,'health_category',None))
        return result
