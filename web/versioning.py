"""Date and commit-count based release versioning."""
import argparse
import datetime
import os
import re
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo


TIMEZONE = ZoneInfo('Asia/Shanghai')
VERSION_PATTERN = re.compile(
    r'^\d{2}\.\d{2}\.\d{2}(?:r\d+)?$'
)


def commit_count(root='.'):
    shallow = subprocess.check_output(
        ['git', '-C', str(root), 'rev-parse', '--is-shallow-repository'],
        text=True,
    ).strip()
    if shallow == 'true':
        raise RuntimeError('完整 Git 历史不可用，无法计算提交总数。')
    value = subprocess.check_output(
        ['git', '-C', str(root), 'rev-list', '--count', 'HEAD'],
        text=True,
    ).strip()
    count = int(value)
    if count < 1:
        raise ValueError('Git 仓库没有可用提交。')
    return count


def date_version(day=None, count=None, root='.'):
    day = day or datetime.datetime.now(TIMEZONE).date()
    count = commit_count(root) if count is None else int(count)
    if count < 1:
        raise ValueError('提交次数必须大于 0。')
    return f'{day:%y.%m.%d}r{count}'


def resolve_version(
    ref_type='', ref_name='', *, day=None, count=None, root='.'
):
    if ref_type == 'tag':
        candidate = str(ref_name or '').strip()
        if candidate.startswith('v'):
            candidate = candidate[1:]
        if VERSION_PATTERN.fullmatch(candidate):
            return candidate
    return date_version(day=day, count=count, root=root)


def release_notes(version, source='RELEASE_NOTES.md'):
    try:
        text = Path(source).read_text(encoding='utf-8')
    except OSError:
        return ''
    match = re.search(
        rf'^## {re.escape(version)}\s*$(.*?)(?=^## |\Z)',
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    return match.group(1).strip() if match else ''


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Print the date and commit-count based application version.'
    )
    parser.add_argument(
        '--ref-type', default=os.getenv('GITHUB_REF_TYPE', '')
    )
    parser.add_argument(
        '--ref-name', default=os.getenv('GITHUB_REF_NAME', '')
    )
    parser.add_argument('--root', default='.')
    parser.add_argument('--notes-file', default='')
    parser.add_argument('--notes-source', default='RELEASE_NOTES.md')
    args = parser.parse_args(argv)
    version = resolve_version(
        args.ref_type,
        args.ref_name,
        root=args.root,
    )
    if args.notes_file:
        notes = release_notes(version, args.notes_source)
        Path(args.notes_file).write_text(
            notes + ('\n' if notes else ''),
            encoding='utf-8',
        )
    print(version)


if __name__ == '__main__':
    main()
