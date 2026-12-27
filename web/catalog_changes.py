"""Directory differences and explicit, revision-checked management updates."""
from collections import defaultdict
import hashlib
import json

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .catalog import name_key, parse_mapping_entries, mapping_text
from .change_history import snapshot
from .models import CatalogChange, Channel, Channel_list

ACTIONS = {'replace_ids':'替换疑似变更的来源 ID','sync_names':'同步频道显示名称',
           'disable_removed':'停用下架频道','add_channels':'将新增条目加入频道','dismiss':'忽略所选变更'}


def previous_rows(rows):
    return {key:{'out_name':row.out_name,'is_alive':row.is_alive} for key,row in rows.items()}


def record_refresh(source, previous, current):
    added={key:row for key,row in current.items() if key not in previous}
    removed={key:row for key,row in previous.items() if key not in current and row['is_alive']}
    old_names=defaultdict(list);new_names=defaultdict(list)
    # A namesake that stayed online makes the pairing ambiguous, too.
    for key, row in previous.items():
        if row['is_alive']:
            old_names[name_key(row['out_name'])].append(key)
    for key, row in current.items():
        new_names[name_key(row['out_name'])].append(key)
    paired_old=set();paired_new=set();events=[]
    for name,old_ids in old_names.items():
        new_ids=new_names.get(name,[])
        if name and len(old_ids)==len(new_ids)==1 and old_ids[0] in removed and new_ids[0] in added:
            old,new=old_ids[0],new_ids[0];paired_old.add(old);paired_new.add(new)
            events.append(CatalogChange(source=source,kind='id_changed',old_id=old,new_id=new,
                                        old_name=removed[old]['out_name'],new_name=added[new]['out_name']))
    for key,row in added.items():
        if key not in paired_new: events.append(CatalogChange(source=source,kind='added',new_id=key,new_name=row['out_name']))
    for key,row in removed.items():
        if key not in paired_old: events.append(CatalogChange(source=source,kind='removed',old_id=key,old_name=row['out_name']))
    for key,row in current.items():
        if key not in previous: continue
        old=previous[key]
        if not old['is_alive']:
            events.append(CatalogChange(source=source,kind='returned',old_id=key,new_id=key,old_name=old['out_name'],new_name=row['out_name']))
        elif old['out_name']!=row['out_name']:
            events.append(CatalogChange(source=source,kind='renamed',old_id=key,new_id=key,old_name=old['out_name'],new_name=row['out_name']))
    CatalogChange.objects.bulk_create(events,batch_size=500)
    return len(events)


def channel_mappings(pairs=None):
    result=defaultdict(list)
    if pairs is not None and not pairs:
        return result
    for channel in Channel.objects.order_by('pk'):
        try:
            for pair in parse_mapping_entries(channel.channel_id):
                if pairs is None or pair in pairs:
                    result[pair].append(channel)
        except ValidationError:pass
    return result


def actions_for(user, trusted=False):
    if trusted:
        return dict(ACTIONS)
    if not user.has_perm('web.change_catalogchange'):
        return {}
    if not user.has_perm('web.change_channel'):
        return {'dismiss': ACTIONS['dismiss']}
    can_add = user.has_perms(('web.add_channel', 'web.change_channel_list'))
    return {key: label for key, label in ACTIONS.items() if key != 'add_channels' or can_add}


def plan(ids, action, user, trusted=False):
    if action not in ACTIONS or not ids or len(ids)>200 or len(ids)!=len(set(ids)):
        raise ValidationError('请选择 1–200 条变更以及有效操作。')
    if not trusted and action not in actions_for(user):
        raise PermissionDenied
    events=list(CatalogChange.objects.filter(pk__in=ids).order_by('pk'))
    if len(events)!=len(ids) or any(row.status!='pending' for row in events):
        raise ValidationError('变更记录已处理或删除，请刷新后重新选择。')
    updates={};creates=[];directory=[]
    pairs = {(event.source, identity) for event in events for identity in (event.old_id, event.new_id)
             if identity and action != 'dismiss'}
    mappings=channel_mappings(pairs)
    entries = {(row.source, row.out_channel_id): row for row in Channel_list.objects.filter(
        source__in={key for key, _ in pairs}, out_channel_id__in={identity for _, identity in pairs})}
    seen = set()
    seen_old = set()
    kinds={'replace_ids':{'id_changed'},'sync_names':{'renamed'},'disable_removed':{'removed'},
           'add_channels':{'added','returned'},'dismiss':{}}
    for event in events:
        if action=='dismiss':continue
        if event.kind not in kinds[action]:raise ValidationError('所选变更类型与操作不匹配，请分别处理。')
        identity=event.new_id or event.old_id
        pair = event.source, identity
        if pair in seen:
            raise ValidationError('同一目录条目选中了多次变更，请只选择最新一条。')
        seen.add(pair)
        row = entries.get(pair)
        if action!='disable_removed' and (not row or not row.is_alive or row.out_name!=event.new_name):
            raise ValidationError('来源目录已再次变化，请刷新后使用最新变更。')
        if action in ('replace_ids', 'disable_removed'):
            old = entries.get((event.source, event.old_id))
            if not old or old.is_alive or old.out_name != event.old_name:
                raise ValidationError('原目录条目已重新上架或发生变化，请核对最新目录。')
            old_key = (event.source, event.old_id)
            if old_key in seen_old:
                raise ValidationError('同一原目录条目选中了多次变更，请只选择最新一条。')
            seen_old.add(old_key)
        if action=='add_channels':
            if mappings.get((event.source,event.new_id)):raise ValidationError('该目录频道已加入管理列表，请忽略此记录或检查已有频道。')
            directory.append(row);continue
        for channel in mappings.get((event.source,event.old_id),[]):
            if channel.pk not in updates:updates[channel.pk]={'channel':channel,'before':snapshot(channel),'after':snapshot(channel)}
            item=updates[channel.pk]
            if action=='replace_ids':
                pairs=parse_mapping_entries(item['after']['channel_id'])
                pairs=[(source,event.new_id) if (source,identifier)==(event.source,event.old_id) else (source,identifier) for source,identifier in pairs]
                item['after']['channel_id']=mapping_text(pairs)
            elif action=='sync_names':
                if item.setdefault('target_name', event.new_name) != event.new_name:
                    raise ValidationError('所选来源为同一频道提供了不同名称，请单独选择。')
                item['after']['name']=event.new_name
            else:item['after']['ineed']=0
    if directory:
        from .catalog_additions import plan as addition_plan
        creates=addition_plan(directory,'separate',{})
    payload={'events':[[row.pk,row.source,row.kind,row.old_id,row.new_id,row.old_name,row.new_name,row.status] for row in events],
             'updates':[{'pk':pk,'before':item['before'],'after':item['after']} for pk,item in updates.items()],
             'creates':creates}
    digest=hashlib.sha256(json.dumps(payload,ensure_ascii=False,default=str,sort_keys=True).encode()).hexdigest()
    return events,updates,creates,digest


def preview(ids, action, user, trusted=False):
    events,updates,creates,digest=plan(ids,action,user,trusted=trusted)
    token=signing.dumps({'ids':ids,'action':action,'user':user.pk if user else 0,'digest':digest},salt='catalog-change',compress=True)
    rows=[{'name':item['channel'].name,'pk':pk,'before':item['before'],'after':item['after']} for pk,item in updates.items()]
    rows.extend({'name':item['fields']['name'],'pk':None,'before':{},'after':item['fields']} for item in creates)
    return rows,token


def apply(token, user, trusted=False):
    data=signing.loads(token,salt='catalog-change',max_age=1800)
    if data.get('user')!=(user.pk if user else 0):raise ValidationError('确认凭证与当前账号不符。')
    from .db_retry import write_transaction
    with write_transaction():
        events,updates,creates,digest=plan(data['ids'],data['action'],user,trusted=trusted)
        if digest!=data['digest']:raise ValidationError('频道或目录已发生变化，请重新预览。')
        for item in updates.values():
            channel=item['channel']
            for key,value in item['after'].items():setattr(channel,key,value)
            channel.full_clean();channel.save()
        for item in creates:
            channel=Channel(**item['fields']);channel.full_clean();channel.save()
        CatalogChange.objects.filter(pk__in=data['ids']).update(
            status='dismissed' if data['action']=='dismiss' else 'applied',handled_at=timezone.now(),handled_by=user)
        if (updates or creates) and (trusted or (user and user.has_perm('web.add_task'))):
            from .tasks import enqueue
            transaction.on_commit(lambda:enqueue('xml',user=user,params={'catalog_changes':data['ids']}),robust=True)
    return len(events),len(updates)+len(creates)
