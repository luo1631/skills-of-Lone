"""Small, read-only Markdown count/link helper; semantic review stays with readers."""
from __future__ import annotations

import argparse
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

from workspace import Refused, member, plain_path, root_path

INLINE = re.compile(r"!?\[[^\]\n]*\]\(\s*(<[^>]+>|[^\s()]+)(?:\s+\"[^\"]*\")?\s*\)")


def nonspace(text: str) -> int:
    return sum(not char.isspace() for char in text)


def prose_and_fences(text: str) -> tuple[str, bool]:
    lines, opened = [], None
    for line in text.splitlines():
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if match:
            token, tail = match.groups()
            if opened is None:
                opened = (token[0], len(token))
            elif token[0] == opened[0] and len(token) >= opened[1] and not tail.strip():
                opened = None
            lines.append("")
        else:
            lines.append(line if opened is None else "")
    return "\n".join(lines), opened is None


def mask_inline_code(text: str) -> str:
    return re.sub(r"(`+).*?\1", lambda match: " " * len(match[0]), text, flags=re.DOTALL)


class HtmlAnchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.ids.update(value for key, value in attrs if key == "id" and value)


def anchors(text: str) -> set[str]:
    body, _ = prose_and_fences(text)
    parser = HtmlAnchors()
    parser.feed(mask_inline_code(body))
    parser.close()
    result = parser.ids
    for line in body.splitlines():
        heading = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            # Basic GitHub-style slug only; duplicate-heading suffixes/custom
            # renderers require manual verification rather than fabricated pass.
            slug = re.sub(r"[^\w\s-]", "", heading[1].lower())
            result.add(re.sub(r"\s", "-", slug))
    return result


def check_file(root: Path, relative_path: str) -> dict:
    path = member(root, relative_path)
    if not path.is_file():
        raise Refused("document must be a regular file")
    text = path.read_text(encoding="utf-8-sig")
    body, closed = prose_and_fences(text)
    body = mask_inline_code(body)
    links, warnings = [], []
    for match in INLINE.finditer(body):
        raw = match[1].strip("<>")
        windows_local = bool(re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith(("\\\\", "//")))
        if windows_local:
            destination, _, fragment = raw.partition("#")
            destination, anchor = unquote(destination), unquote(fragment)
        else:
            parts = urlsplit(raw)
            if parts.scheme or parts.netloc:
                links.append({"target": raw, "status": "external_unchecked"})
                continue
            destination, anchor = unquote(parts.path), unquote(parts.fragment)
        destination = re.sub(r":\d+$", "", destination)  # local file:line reference
        candidate = Path(os.path.abspath(path.parent / destination)) if destination else path
        item = {"target": raw}
        if not candidate.is_relative_to(root):
            item["status"] = "outside_scope"
        else:
            try:
                plain_path(candidate, must_exist=False)
                if not candidate.is_file():
                    item["status"] = "broken_target"
                elif anchor and candidate.suffix.lower() == ".md":
                    item["status"] = "ok" if anchor in anchors(candidate.read_text(encoding="utf-8-sig")) else "broken_anchor"
                else:
                    item["status"] = "anchor_unchecked" if anchor else "ok"
            except FileNotFoundError:
                item["status"] = "broken_target"
            except Refused as error:
                item["status"] = "unsafe_target"
                item["detail"] = str(error)
        links.append(item)
    if re.search(r"\[[^\]\n]+\]\[[^\]\n]*\]|^\s*\[[^\]]+\]:", body, re.MULTILINE):
        warnings.append("reference-style links require manual review")
    if re.search(r"<(?:a|img)\b[^>]*(?:href|src)=", body, re.I):
        warnings.append("HTML links require manual review")
    return {"path": relative_path, "nonspace_characters": nonspace(text), "fences_closed": closed,
            "links": links, "manual_review": warnings}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--file", action="append", default=[])
    parser.add_argument("--before")
    parser.add_argument("--after")
    args = parser.parse_args(argv)
    try:
        if bool(args.before) != bool(args.after) or not (args.file or args.before):
            raise Refused("supply --file or paired --before and --after")
        root = root_path(args.root)
        names = list(dict.fromkeys([*args.file, *([args.before, args.after] if args.before else [])]))
        rows = [check_file(root, name) for name in names]
        result = {"files": rows, "semantic_fidelity": "requires reader review", "network_checked": False}
        if args.before:
            counts = {row["path"]: row["nonspace_characters"] for row in rows}
            result["comparison"] = {"before": counts[args.before], "after": counts[args.after],
                                    "delta": counts[args.after] - counts[args.before], "scope": names}
        failed = any(not row["fences_closed"] or any(link["status"] in {
            "broken_target", "broken_anchor", "unsafe_target"} for link in row["links"]) for row in rows)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if failed else 0
    except (OSError, ValueError, TypeError) as error:
        print(json.dumps({"status": "refused", "error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
