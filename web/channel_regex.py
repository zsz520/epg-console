"""DIYP fallback aliases, evaluated outside the web worker with a time limit."""
import functools
import json
from pathlib import Path
import re
import subprocess
import sys


def validate_pattern(pattern):
    if not pattern:
        return
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        from django.core.exceptions import ValidationError
        raise ValidationError(f'正则语法错误：{exc.msg}，位置 {getattr(exc, "pos", 0) + 1}。') from None


@functools.lru_cache(maxsize=256)
def match_ids(name, patterns):
    if not patterns:
        return ()
    if len(name) > 200:
        raise ValueError('频道查询名称最多 200 字。')
    try:
        result = subprocess.run([sys.executable, '-I', str(Path(__file__).resolve()), '--match'],
            input=json.dumps([name, patterns]), text=True, encoding='utf-8',
            capture_output=True, timeout=0.75, check=True)
        return tuple(json.loads(result.stdout))
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError, ValueError):
        raise RuntimeError('频道正则匹配超时或执行失败，请检查频道规则。') from None


def lookup(name):
    from .models import Channel
    patterns = tuple(Channel.objects.filter(ineed=1, has_epg=1).exclude(patten__isnull=True)
        .exclude(patten='').order_by('pk').values_list('pk', 'patten'))
    return match_ids(name, patterns)


if __name__ == '__main__' and sys.argv[1:] == ['--match']:
    name, patterns = json.load(sys.stdin)
    found = []
    for identity, pattern in patterns:
        try:
            if re.search(pattern, name, re.IGNORECASE):
                found.append(identity)
                if len(found) == 2:
                    break
        except re.error:
            # Legacy invalid expressions do not break other channel queries.
            continue
    print(json.dumps(found))
