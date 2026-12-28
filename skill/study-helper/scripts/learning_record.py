#!/usr/bin/env python3
"""Locate the package-external learning record; --init creates only if missing."""

import argparse
import os
from pathlib import Path

import _common


def resolve_record(explicit: str | None = None) -> Path:
    configured = explicit or os.environ.get('STUDY_HELPER_RECORD')
    if configured:
        path = Path(configured).expanduser()
    else:
        config = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser()
        path = config / 'study-helper-record.md'
    if not path.is_absolute():
        _common.fail('记录路径必须是绝对路径，避免随工作目录产生不同副本')
    path = path.resolve()
    if path == _common.skill_root() or _common.skill_root() in path.parents:
        _common.fail('用户记录必须位于技能包外')
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description='定位统一学习记录入口；默认只读，不展示画像')
    parser.add_argument('--path', help='明确的绝对路径；其次使用STUDY_HELPER_RECORD')
    parser.add_argument('--init', action='store_true', help='仅在缺失时创建，不覆盖已有入口')
    args = parser.parse_args()
    path = resolve_record(args.path)
    if path.exists() and not path.is_file():
        _common.fail(f'记录位置不是文件: {path}')
    if args.init and not path.exists():
        if not path.parent.is_dir():
            _common.fail(f'父目录不可达，不另建目录或副本: {path.parent}')
        text = _common.render_template('record_template.md', {'date': _common.now_iso()})
        try:
            with path.open('x', encoding='utf-8') as stream:
                stream.write(text)
        except FileExistsError:
            pass  # Another caller created it; never overwrite.
        except OSError as exc:
            _common.fail(f'无法创建记录: {exc}')
    print(f'统一记录入口: {path}')
    print('状态: 已存在（保留原内容）' if path.is_file() else '状态: 未创建；首次保存使用 --init')


if __name__ == '__main__':
    main()
