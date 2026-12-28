#!/usr/bin/env python3
"""Append one learning segment, with sourced optional time; reuse IDs without duplication.

Project: log_session.py <root> [--stage 01] --title topic
Outside a project: log_session.py --record-file <existing-record.md> --title topic
Use --session-id to locate an existing segment; fill/continue it with file tools.
"""

import argparse
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import uuid

import _common


def find_stage_record(root: Path, stage: str) -> Path | None:
    """Return the one stage record; ambiguous historical files require selection."""
    matches = sorted(root.joinpath("sessions").glob(f"{stage}-*.md"))
    if len(matches) > 1:
        _common.fail(f"阶段 {stage} 有多份记录，先确认权威落点，不自动选择: {matches}")
    return matches[0] if matches else None


def one_line(value: str, label: str) -> str:
    if not value.strip() or '\n' in value or '\r' in value:
        _common.fail(f'{label}必须是非空单行文本')
    return value.strip()


def timestamp(value: str | None, label: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        _common.fail(f'{label}必须是ISO 8601时间')
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _common.fail(f'{label}必须带时区偏移，例如2026-10-09T14:00:00+08:00')
    return parsed


def timing_text(args) -> str:
    start = timestamp(args.started_at, '起点')
    end = timestamp(args.ended_at, '终点')
    if end and not start:
        _common.fail('终点需要可靠起点；未知起点时在时间说明中保留线索')
    if bool(start) != bool(args.clock_source):
        _common.fail('起止时间须配 --clock-source，注明时钟/用户提供等实际来源')
    span = None
    if start and end:
        span = (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds() / 60
        if span < 0:
            _common.fail('终点不能早于起点')
    if (args.minutes is not None) != bool(args.time_source):
        _common.fail('--minutes 与 --time-source 必须一起使用')
    if args.minutes is not None:
        if not math.isfinite(args.minutes) or args.minutes < 0:
            _common.fail('学习投入必须是非负有限分钟数')
        if span is not None and args.minutes > span:
            _common.fail('学习投入超过本片段会话跨度，请核对口径，不静默修正')
    clock_source = one_line(args.clock_source, '时钟来源') if args.clock_source else '未知'
    note = one_line(args.time_note, '时间说明') if args.time_note else '中断/等待未知；未由消息间隔推算投入'
    source = {'measured': '实际计时', 'self_report': '用户自报'}.get(args.time_source)
    effort = f'{args.minutes:g} 分钟（{source}）' if source else '未知'
    return '\n'.join([
        '### 时间（本片段唯一记录）',
        f'- 起止：{start.isoformat() if start else "未知"} → {end.isoformat() if end else "未知"}；来源：{clock_source}',
        f'- 会话跨度：{f"{span:g} 分钟" if span is not None else "未知"}（不代表专注时长）',
        f'- 学习投入：{effort}',
        f'- 时间说明：{note}',
    ])


def main() -> None:
    parser = argparse.ArgumentParser(description="记录学习片段；同一ID不重复追加，未知时间不估算")
    parser.add_argument("root", nargs='?', help="学习项目目录，与--record-file二选一")
    parser.add_argument('--record-file', help='项目外学习的已有统一入口文件')
    parser.add_argument("--stage", help="所属阶段号（默认当前阶段）")
    parser.add_argument("--title", default="对话记录", help="会话标题")
    parser.add_argument('--session-id', help='复用已有片段ID；省略则生成新ID')
    parser.add_argument('--started-at', help='可靠起点，ISO 8601带时区；不可用写入时刻倒推')
    parser.add_argument('--ended-at', help='可靠终点，ISO 8601带时区；未知可省略')
    parser.add_argument('--clock-source', help='起止信息的实际来源，非专注时间证明')
    parser.add_argument('--minutes', type=float, help='实际计时或用户自报的学习投入分钟数')
    parser.add_argument('--time-source', choices=['measured', 'self_report'], help='投入的来源')
    parser.add_argument('--time-note', help='约数、已知中断或口径说明；单行')
    args = parser.parse_args()
    if bool(args.root) == bool(args.record_file):
        _common.fail('必须且只能提供项目root或--record-file')
    title = one_line(args.title, '标题')
    segment = args.session_id or uuid.uuid4().hex[:12]
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', segment):
        _common.fail('session-id需为1–64位字母、数字、下划线或连字符')
    timing = timing_text(args)  # Validate all time inputs before any write.
    if args.record_file:
        if args.stage:
            _common.fail('项目外记录不能指定阶段')
        record = Path(args.record_file).resolve()
        if not record.is_file():
            _common.fail('项目外记录入口不存在；先用learning_record.py定位/创建')
        if _common.skill_root() in record.parents:
            _common.fail('用户记录必须位于技能包外')
        stage = '无项目'
        candidates = [record]
    else:
        root = Path(args.root).resolve()
        data = _common.load_manifest(root)
        stage = args.stage or data.get('current_stage')
        if not stage:
            _common.fail('当前焦点未知；先定位所属阶段，规划记录可明确指定--stage 00')
        if not _common.STAGE_RE.fullmatch(stage):
            _common.fail('阶段号必须是两位数字')
        if stage != '00' and stage not in [s['id'] for s in data.get('stages', [])]:
            _common.fail(f'阶段 {stage} 不存在')
        record = find_stage_record(root, stage)
        candidates = list(root.joinpath('sessions').glob('*.md'))
    anchor = f'<a id="session-{segment}"></a>'
    matches = {}
    for candidate in candidates:
        count = candidate.read_text(encoding='utf-8').count(anchor)
        if count:
            matches[candidate] = count
    if matches:
        if matches != {record: 1}:
            _common.fail(f'片段ID位于其他记录或原锚点不唯一，请核对原条目，不重复计时: {matches}')
        print(f'已有学习片段，未重复追加或改写: {record}#session-{segment}')
        print('用文件工具续写原条目并补时间；本次参数没有覆盖已有内容。')
        return
    now = datetime.now().astimezone()
    section = (
        _common.render_template(
            "session_template.md",
            {"date": now.isoformat(timespec='seconds'), "stage": stage,
             "title": title, "session_id": segment, "timing": timing},
        ).rstrip()
        + "\n"
    )

    if record is None:
        # 本阶段首次记录：创建一份会话记录文件
        record = root / "sessions" / f"{stage}-{_common.slugify(title, 'session')}.md"
        record.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"# 阶段 {stage} 会话记录\n\n"
            "> 本文件 = 本阶段**一份**会话记录：各次对话核心要点累积于此；阶段结束另出总结（`summaries/`）。\n\n"
        )
        record.write_text(header + section, encoding="utf-8")
    else:
        with record.open("a", encoding="utf-8") as fh:
            fh.write("\n\n" + section)

    print(f"已追加到阶段记录: {record}")
    print(f'学习片段: {record}#session-{segment}')
    print("用文件工具填写实际内容；续聊复用本ID，时间不重复计入；无反馈不声称掌握。")


if __name__ == "__main__":
    main()
