#!/usr/bin/env python3
"""Read-only skills.sh discovery, using the endpoint used by upstream find.ts.

No installation, dependency download, file writes, or model call. A result is a
candidate for reading, never a claim about skill quality or source contents.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

API = "https://skills.sh/api/search"
MAX_BYTES = 1024 * 1024
OWNER = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,38})\Z")
SEGMENT = re.compile(r"[a-zA-Z0-9_.-]+\Z")


def safe_segments(value: object, count: int) -> list[str]:
    if not isinstance(value, str):
        raise ValueError("搜索结果缺少有效来源/标识")
    parts = value.split("/")
    if len(parts) != count or any(p in (".", "..") or not SEGMENT.fullmatch(p) for p in parts):
        raise ValueError("搜索结果来源/标识格式变化；需人工核对服务")
    return parts


def normalize_entry(entry: object, owner: str | None) -> dict:
    if not isinstance(entry, dict):
        raise ValueError("搜索条目不是对象")
    source = safe_segments(entry.get("source"), 2)
    if not OWNER.fullmatch(source[0]):
        raise ValueError("搜索条目来源不是有效 GitHub owner；不能拼接仓库链接")
    identity = safe_segments(entry.get("id"), 3)
    if identity[:2] != source or (owner and source[0].casefold() != owner.casefold()):
        raise ValueError("搜索条目来源与标识/owner 不一致")
    name = entry.get("name")
    installs = entry.get("installs")
    if (not isinstance(name, str) or not name.strip() or len(name) > 200
            or any(ord(c) < 32 or ord(c) == 127 for c in name)
            or isinstance(installs, bool) or not isinstance(installs, int) or installs < 0):
        raise ValueError("搜索条目名称/热度格式无效")
    return {"name": name, "source": "/".join(source), "id": "/".join(identity),
            "installs": installs,
            "catalog_url": "https://skills.sh/" + "/".join(quote(p, safe="") for p in identity),
            "repository_url": "https://github.com/" + "/".join(source),
            "verification": "candidate_only"}


def normalize(data: object, owner: str | None) -> dict:
    """Reject invalid entries individually; a malformed envelope still fails."""
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        raise ValueError("搜索响应缺少 skills 数组；不能当成零结果")
    rows, rejected = [], []
    for index, entry in enumerate(data["skills"]):
        try:
            rows.append(normalize_entry(entry, owner))
        except ValueError as exc:
            rejected.append({"index": index, "reason": str(exc)})
    return {"skills": rows, "rejected": rejected, "received_count": len(data["skills"])}


def search(query: str, owner: str | None, limit: int, timeout: float) -> dict:
    params = {"q": query, "limit": str(limit)}
    if owner:
        params["owner"] = owner
    url = API + "?" + urlencode(params)
    result = {"query": query, "request_url": url, "owner": owner,
              "retrieved_at": datetime.now(timezone.utc).isoformat()}
    try:
        request = Request(url, headers={"Accept": "application/json", "User-Agent": "local-skill-search/1.0"})
        with urlopen(request, timeout=timeout) as response:
            payload = response.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise ValueError("搜索响应超过 1 MiB 上限")
        normalized = normalize(json.loads(payload), owner)
        rows, rejected = normalized["skills"], normalized["rejected"]
        status = "partial" if rows and rejected else "failed" if rejected else "ok"
        result.update(status=status, skills=rows[:limit], count=len(rows[:limit]),
                      rejected=rejected, rejected_count=len(rejected),
                      received_count=normalized["received_count"])
        if status == "failed":
            result["error"] = "搜索响应非空，但所有条目均未通过校验"
    except (HTTPException, OSError, ValueError) as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
    return result


def discover(queries: list[str], owner: str | None = None, limit: int = 5, timeout: float = 10) -> dict:
    if (not 1 <= len(queries) <= 3 or any(not isinstance(q, str) or len(q.strip()) < 2 or len(q) > 200 for q in queries)
            or (owner is not None and not OWNER.fullmatch(owner))
            or not 1 <= limit <= 20 or not 0 < timeout <= 30):
        raise ValueError("需要 1–3 个 2–200 字符的公开查询；limit 1–20，timeout 0–30 秒及有效 owner")
    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        results = list(pool.map(lambda q: search(q.strip(), owner, limit, timeout), queries))
    statuses = [r["status"] for r in results]
    status = "ok" if all(s == "ok" for s in statuses) else "partial" if any(s in ("ok", "partial") for s in statuses) else "failed"
    return {"schema_version": 1, "provider": "skills.sh", "status": status,
            "queries": results, "next_step": "读取原仓库 SKILL.md/相关资源后判断可借鉴方法或引入适配；未验证正文与质量"}


def main() -> int:
    parser = argparse.ArgumentParser(description="批量检索技能候选；不安装、不将热度当作质量")
    parser.add_argument("queries", nargs="+", help="1–3 个各自加引号的公开查询")
    parser.add_argument("--owner", help="可选 GitHub owner")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=10)
    args = parser.parse_args()
    try:
        result = discover(args.queries, args.owner, args.limit, args.timeout)
    except ValueError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
