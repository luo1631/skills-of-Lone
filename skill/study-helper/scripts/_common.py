"""study-helper 共享工具：清单读写、时间戳、安全文件名、模板复制。纯标准库。"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path

MANIFEST = "study.json"
SCHEMA_VERSION = "1.0"
STAGE_RE = re.compile(r"^\d{2}$")


def skill_root() -> Path:
    """scripts/ 的上一级 = 技能根目录。"""
    return Path(__file__).resolve().parent.parent


def asset(name: str) -> Path:
    return skill_root() / "assets" / name


def fail(message: str) -> None:
    print(f"错误: {message}")
    sys.exit(1)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def slugify(text: str, fallback: str = "note") -> str:
    """生成安全的 Windows 文件名 slug（保留中文/字母/数字/连字符）。"""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", text)
    text = re.sub(r"\s+", "-", text.strip())
    text = re.sub(r"-+", "-", text).strip("-")
    return text[:60] or fallback


def load_manifest(root: Path) -> dict:
    path = root / MANIFEST
    if not path.is_file():
        fail(f"不是学习项目（缺少 {MANIFEST}）: {root}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        fail(f"{MANIFEST} 无法解析: {exc}")
    if not isinstance(data, dict):
        fail(f"{MANIFEST} 顶层必须是对象")
    return data


def save_manifest(root: Path, data: dict) -> None:
    data["updated_at"] = now_iso()
    (root / MANIFEST).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def new_manifest(name: str, target: str, existing: list[str]) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "name": name,
        "target": target,
        "created_at": now_iso(),
        "status": "active",
        "background": "",
        "goals": "",
        "preferences": "",
        "existing_assets": existing,
        "current_stage": None,
        "stages": [],
        "updated_at": now_iso(),
    }


def render_template(template_name: str, placeholders: dict | None = None) -> str:
    """把 assets 模板渲染为字符串，按需替换 {key} 占位符。"""
    text = asset(template_name).read_text(encoding="utf-8")
    for key, value in (placeholders or {}).items():
        text = text.replace("{" + key + "}", str(value))
    return text


def write_template(dest: Path, template_name: str, placeholders: dict | None = None) -> Path:
    """把 assets 模板写入目标位置（新文件）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render_template(template_name, placeholders), encoding="utf-8")
    return dest
