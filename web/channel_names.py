"""Literal, configurable DIYP name cleanup; never changes stored channels."""
import re
from django.core.exceptions import ValidationError


def replacement_pairs(lines):
    if isinstance(lines, str):
        lines = lines.splitlines()
    if len(lines) > 100:
        raise ValidationError('最多填写 100 条替换规则。')
    pairs = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        before, separator, after = line.partition('=>')
        before, after = before.strip(), after.strip()
        if not separator or not before or len(before) > 100 or len(after) > 100:
            raise ValidationError(f'第 {number} 行使用“原文字=>新文字”，原文字不能为空，每段最多 100 字。')
        pairs.append((before, after))
    return pairs


def normalize_name(channel, opts):
    if not opts['diyp_normalize_enabled']:
        return channel
    text = channel.upper() if opts['diyp_normalize_uppercase'] else channel
    if opts['diyp_normalize_format_tags']:
        text = re.sub(r'\[.*?\]|[0-9\.]+M|[0-9]{3,4}[pP]?|[0-9\.]+FPS', '', text, flags=re.I)
    terms = opts['diyp_normalize_remove_terms']
    if isinstance(terms, str):
        terms = terms.splitlines()
    terms = sorted(set(term.strip() for term in terms if term.strip()), key=lambda term: (-len(term), term))
    if terms:
        text = re.sub('|'.join(re.escape(term) for term in terms), '', text, flags=re.I)
    if opts['diyp_normalize_whitespace']:
        text = re.sub(r'\s+', '', text)
    text = text.strip()
    if opts['diyp_normalize_cctv']:
        text = re.sub(r'CCTV0+(\d+)', r'CCTV\1', text, flags=re.I)
        upper = text.upper()
        if 'CCTV' in upper and 'CCTV4K' not in upper and 'CCTV5+' not in upper:
            if re.search(r'CCTV[0-9+]{1,2}[48]?K?', text, re.I):
                text = re.sub('4K', '', text, count=1, flags=re.I)
            elif re.search(r'CCTV[^0-9]+', text, re.I):
                text = re.sub('CCTV', '', text, count=1, flags=re.I)
    for before, after in replacement_pairs(opts['diyp_normalize_replacements']):
        text = re.sub(re.escape(before), lambda match: after, text, flags=re.I)
    return text
