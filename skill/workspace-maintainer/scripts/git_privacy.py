"""Read-only Git path/tracking review. Never reads working-file secret contents."""
from __future__ import annotations

import argparse
import fnmatch
from itertools import chain, islice
import json
from pathlib import Path
import shutil
import subprocess
import sys

from workspace import Refused, relative, root_path


def git(root: Path, args: list[str], *, data: bytes | None = None, allowed=(0,), literal=False) -> bytes:
    prefix = ["git", "-C", str(root), *(["--literal-pathspecs"] if literal else [])]
    result = subprocess.run([*prefix, *args], input=data, capture_output=True, timeout=30)
    if result.returncode not in allowed:
        # Git stderr can include user-controlled text; report command class only.
        raise Refused(f"git {args[0]} failed with exit {result.returncode}; no content emitted")
    return result.stdout


def paths(raw: bytes) -> set[str]:
    return {value.decode("utf-8", errors="surrogateescape") for value in raw.split(b"\0") if value}


def path_basis(name: str, explicit: list[str]) -> tuple[str, list[str]] | None:
    if any(name.casefold() == item.casefold() or name.casefold().startswith(item.casefold() + "/") for item in explicit):
        return "user_private_path", ["user-specified path/prefix"]
    parts = name.replace("\\", "/").lower().split("/")
    base = parts[-1]
    rules = []
    if base in {"personal-divider-current.md", "personal-divider-decisions.md", "study-helper-record.md"}:
        rules.append("known private personal-record filename")
    if base == ".env" or base.startswith(".env."):
        rules.append("environment-file name")
    if any(fnmatch.fnmatchcase(base, pattern) for pattern in ("*credentials*", "*secret*", "*.pem", "*.key", "id_rsa*", "id_ed25519*")):
        rules.append("credential/key-like name")
    if any(part in {"private", ".private", "personal", "personal-records", "exports"} for part in parts[:-1]):
        rules.append("private/record/export-like directory")
    if not rules:
        return None
    template = any(token in base for token in (".example", ".sample", ".template")) or base.startswith(("example.", "sample.", "template."))
    return ("template_candidate" if template else "sensitive_path_candidate"), rules


def prioritized_paths(names: list[str], explicit: list[str], limit: int) -> tuple[list[str], list[dict]]:
    if not explicit:
        return names[:limit], []

    folded_names = [(name, name.casefold()) for name in names]
    direct, descendants, matches = [], [], {}
    for scope in dict.fromkeys(explicit):
        key = scope.casefold()
        exact = [name for name, folded in folded_names if folded == key]
        children = [name for name, folded in folded_names if folded.startswith(key + "/")]
        direct.extend(exact)
        descendants.extend(children)
        matches[scope] = exact + children

    ordered = dict.fromkeys(chain(direct, descendants, names))
    selected = list(islice(ordered, limit))
    covered = set(selected)
    coverage = []
    for scope, matching in matches.items():
        count = sum(name in covered for name in matching)
        status = "not_found_in_git_paths" if not matching else "complete" if count == len(matching) else "partial"
        coverage.append({"path_scope": scope, "status": status,
                         "matching_paths": len(matching), "paths_considered": count})
    return selected, coverage


def review(root: Path, explicit=None, *, history=False, max_paths=5000) -> dict:
    explicit = [relative(value) for value in (explicit or [])]
    if max_paths < 1:
        raise Refused("max-paths must be positive")
    if history and not explicit:
        raise Refused("history review requires explicit --private-path scopes")
    top = Path(git(root, ["rev-parse", "--show-toplevel"]).decode().strip())
    if top != root:
        raise Refused("use the exact Git worktree root")
    indexed = paths(git(root, ["ls-files", "-z", "--cached"]))
    untracked = paths(git(root, ["ls-files", "-z", "--others", "--exclude-standard"]))
    ignored = paths(git(root, ["ls-files", "-z", "--others", "--ignored", "--exclude-standard"]))
    head_probe = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"], capture_output=True, timeout=30)
    if head_probe.returncode == 0:
        committed = paths(git(root, ["ls-tree", "-r", "-z", "--name-only", "HEAD"]))
    else:
        committed = set()
    staged_raw = git(root, ["diff", "--cached", "--name-status", "-z", "--no-renames"]).split(b"\0")
    staged = {}
    for index in range(0, len(staged_raw) - 1, 2):
        if staged_raw[index]:
            staged[staged_raw[index + 1].decode("utf-8", errors="surrogateescape")] = staged_raw[index].decode("ascii")
    all_paths = sorted(indexed | untracked | ignored | committed | set(staged))
    selected, explicit_scopes = prioritized_paths(all_paths, explicit, max_paths)
    truncated = len(all_paths) > len(selected)
    candidates = [(name, path_basis(name, explicit)) for name in selected]
    names = [name for name, basis in candidates if basis]
    ignore = {}
    if names:
        raw = git(root, ["check-ignore", "--no-index", "-z", "-v", "--stdin"],
                  data=b"\0".join(name.encode("utf-8", errors="surrogateescape") for name in names) + b"\0", allowed=(0, 1))
        fields = raw.split(b"\0")
        for index in range(0, len(fields) - 3, 4):
            source, line, pattern, name = fields[index:index + 4]
            ignore[name.decode("utf-8", errors="surrogateescape")] = {
                "matches": not pattern.startswith(b"!"), "source": source.decode("utf-8", errors="surrogateescape"),
                "line": int(line), "pattern": "redacted; matching/negation status only"}
    rows = []
    for name, basis in candidates:
        if basis is None:
            continue
        kind, rules = basis
        current = name in indexed
        ignored_now = ignore.get(name, {}).get("matches", False)
        if current:
            state = "tracked_and_matches_ignore" if ignored_now else "tracked"
        elif name in staged and staged[name].startswith("D"):
            state = "staged_removal_history_may_remain"
        elif name in ignored:
            state = "untracked_ignored"
        else:
            state = "untracked_not_ignored"
        rows.append({"path": name, "kind": kind, "basis": rules, "tracking_state": state,
                     "in_HEAD": name in committed, "in_index": current, "staged_change": staged.get(name),
                     "ignore": ignore.get(name, {"matches": False}),
                     "assessment": "template_requires_review_not_automatic_leak" if kind == "template_candidate" else
                         ("ignored_untracked_still_review_scope" if state == "untracked_ignored" else "review_required")})
    history_rows = []
    for name in explicit if history else []:
        raw = git(root, ["log", "--all", "-1", "--format=%H", "--", name], literal=True)
        history_rows.append({"path_scope": name, "status": "present_in_local_reachable_history" if raw.strip()
                             else "not_found_in_local_reachable_history", "latest_matching_commit": raw.decode("ascii").strip() or None})
    return {"schema_version": 1, "root": str(root), "status": "partial" if truncated else "ok",
            "max_paths": max_paths, "paths_considered": len(selected), "truncated": truncated,
            "candidates": rows, "explicit_scopes": explicit_scopes, "history_checks": history_rows,
            "gitleaks_available": shutil.which("gitleaks") is not None,
            "content_scan": "not_run; path/status review only", "remote_publication": "unknown; no network query",
            "limits": "names are review candidates, not proof of secrets or leaks; ignored/tracked/history are distinct"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--private-path", action="append", default=[])
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--max-paths", type=int, default=5000)
    args = parser.parse_args(argv)
    try:
        result = review(root_path(args.root), args.private_path, history=args.history, max_paths=args.max_paths)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 1 if result["truncated"] else 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "refused", "error": str(error)}, ensure_ascii=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
