"""Bounded inventory and receipt-driven regular-file quarantine; no deletion policy.

Single-operator maintenance, not a security sandbox or cross-file transaction.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import subprocess
import sys
import uuid

SCHEMA = 1
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class Refused(ValueError):
    pass


def plain_path(path: Path, *, must_exist: bool = True) -> Path:
    """Check every lexical ancestor before resolve, including ancestors of root."""
    path = Path(os.path.abspath(path))
    for component in path.parts[1:]:
        relative(component)  # reject ADS/device/trailing-dot aliases in outputs too
    for part in [*reversed(path.parents), path]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            if must_exist:
                raise Refused(f"missing path: {part}")
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE:
            raise Refused(f"symlink/reparse path refused: {part}")
    return path


def root_path(path: str | Path) -> Path:
    result = plain_path(Path(path))
    if not result.is_dir() or result == Path(result.anchor):
        raise Refused("root must be an existing directory below filesystem root")
    return result


def relative(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Refused("relative path must be a non-empty string")
    win = PureWindowsPath(value)
    parts = value.replace("\\", "/").split("/")
    if win.is_absolute() or win.drive or value.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise Refused(f"unsafe relative path: {value}")
    if any(":" in p for p in parts):
        raise Refused("colon/alternate stream refused")
    if any(p.rstrip(" .") != p or p.split(".")[0].upper() in {
            "CON", "PRN", "AUX", "NUL", *{f"COM{i}" for i in range(1, 10)},
            *{f"LPT{i}" for i in range(1, 10)}} for p in parts):
        raise Refused("Windows alias/device path refused")
    return "/".join(parts)


def member(root: Path, rel: str, *, must_exist: bool = True) -> Path:
    rel = relative(rel)
    candidate = plain_path(root.joinpath(*rel.split("/")), must_exist=must_exist)
    if not candidate.is_relative_to(root) or candidate == root:
        raise Refused("path escaped root")
    return candidate


def overlaps(a: str, b: str) -> bool:
    # Casefold protects Windows case aliases; deliberately conservative elsewhere.
    aa, bb = a.casefold(), b.casefold()
    return aa == bb or aa.startswith(bb + "/") or bb.startswith(aa + "/")


def sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def identity(path: Path) -> dict:
    plain_path(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise Refused(f"only regular files supported: {path}")
    digest = sha_file(path)
    after = path.stat()
    keys = ("st_dev", "st_ino", "st_size", "st_mtime_ns")
    if any(getattr(before, k) != getattr(after, k) for k in keys):
        raise Refused(f"file changed while hashing: {path}")
    return {"device": after.st_dev, "inode": after.st_ino, "size": after.st_size,
            "mtime_ns": after.st_mtime_ns, "sha256": digest}


def directory_identity(path: Path) -> dict:
    info = plain_path(path).stat()
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f"expected directory: {path}")
    return {"device": info.st_dev, "inode": info.st_ino}


def canonical(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest_json(data: dict) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()


def load_json(path: str | Path) -> dict:
    source = plain_path(Path(path))
    if not source.is_file():
        raise Refused("JSON source must be a regular file")
    result = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(result, dict):
        raise Refused("JSON object required")
    return result


def write_new(path: str | Path, data: dict) -> Path:
    target = plain_path(Path(path), must_exist=False)
    if not target.parent.is_dir():
        raise Refused("output parent must already exist")
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    return target


def save_receipt(path: Path, data: dict) -> None:
    plain_path(path)
    # Only the script-owned receipt is replaced; a staged complete JSON survives
    # interruption before replacement. No payload file is overwritten.
    staged = path.with_name(path.name + "." + uuid.uuid4().hex + ".pending")
    write_new(staged, data)
    plain_path(path)
    os.replace(staged, path)


def git_status(root: Path) -> dict:
    def run(args: list[str]):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=20)
    try:
        probe = run(["rev-parse", "--show-toplevel"])
        if probe.returncode:
            return {"status": "not_repository", "files": {}}
        top = Path(os.fsdecode(probe.stdout.strip()))
        result = run(["status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "."])
        if result.returncode:
            return {"status": "error", "files": {}, "detail": "git status failed"}
        fields = result.stdout.split(b"\0")
        files, index = {}, 0
        while index < len(fields) and fields[index]:
            field = os.fsdecode(fields[index])
            code, name = field[:2], field[3:]
            absolute = top / name
            if absolute.is_relative_to(root):
                files[absolute.relative_to(root).as_posix()] = code
            index += 2 if "R" in code or "C" in code else 1
        return {"status": "ok", "files": files}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"status": "unavailable", "files": {}, "detail": type(error).__name__}


def inventory(root: Path, max_files=1500, max_depth=6, max_hash_bytes=4_194_304,
              max_text_bytes=131_072, max_text_total_bytes=2_097_152,
              max_reference_work=8_388_608) -> dict:
    if min(max_files, max_depth, max_hash_bytes, max_text_bytes, max_text_total_bytes, max_reference_work) < 1:
        raise Refused("inventory limits must be positive")
    entries, texts, hashes, notes = [], {}, {}, []
    truncated, text_bytes = False, 0
    # Bounded scandir avoids materializing unbounded directory contents. The scan
    # order is filesystem order; presentation is sorted after the cap.
    stack = [(root, 0)]
    while stack and len(entries) < max_files:
        directory, depth = stack.pop()
        try:
            plain_path(directory)
            with os.scandir(directory) as children:
                for child in children:
                    if child.name == ".git":
                        continue
                    if len(entries) >= max_files:
                        truncated = True
                        break
                    path = Path(child.path)
                    rel = path.relative_to(root).as_posix()
                    info = child.stat(follow_symlinks=False)
                    entry = {"path": rel, "size": info.st_size, "type": "other"}
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE:
                        entry["type"] = "reparse_skipped"
                    elif stat.S_ISDIR(info.st_mode):
                        entry["type"] = "directory"
                        if depth < max_depth - 1:
                            stack.append((path, depth + 1))
                        else:
                            truncated = True
                    elif stat.S_ISREG(info.st_mode):
                        entry["type"] = "file"
                        try:
                            if info.st_size <= max_hash_bytes:
                                ident = identity(path)
                                entry["sha256"] = ident["sha256"]
                                hashes.setdefault(ident["sha256"], []).append(rel)
                            if info.st_size <= max_text_bytes and text_bytes + info.st_size <= max_text_total_bytes:
                                texts[rel] = plain_path(path).read_text(encoding="utf-8")
                                text_bytes += info.st_size
                            elif info.st_size <= max_text_bytes:
                                truncated = True
                        except UnicodeError:
                            pass
                        except (OSError, Refused) as error:
                            entry["error"] = str(error)
                    entries.append(entry)
        except (OSError, Refused) as error:
            notes.append({"path": str(directory), "error": str(error)})
    truncated = truncated or bool(stack)
    state = git_status(root)
    for entry in entries:
        entry["git_status"] = state["files"].get(entry["path"], "unknown_or_clean")
    # Literal hints only, bounded by scan count/text cap. Return locations, never
    # document contents. A basename can be ambiguous and is labelled accordingly.
    hints, reference_work, exhausted = [], 0, False
    candidates = [e["path"] for e in entries if e["type"] == "file"]
    for text_path, body in texts.items():
        for number, line in enumerate(body.splitlines(), 1):
            for candidate in candidates:
                reference_work += max(len(line), 1)
                if reference_work > max_reference_work:
                    truncated, exhausted = True, True
                    break
                if candidate != text_path and (candidate in line or Path(candidate).name in line):
                    hints.append({"from": text_path, "line": number, "candidate": candidate,
                                  "basis": "literal_path_or_basename"})
                    if len(hints) >= max_files:
                        truncated = True
                        break
            if len(hints) >= max_files or exhausted:
                break
        if len(hints) >= max_files or exhausted:
            break
    return {"schema_version": SCHEMA, "root": str(root), "entries": sorted(entries, key=lambda e: e["path"]),
            "duplicates": [paths for paths in hashes.values() if len(paths) > 1],
            "reference_hints": hints, "git": state, "truncated": truncated, "notes": notes,
            "limits": {"max_files": max_files, "max_depth": max_depth,
                       "max_hash_bytes": max_hash_bytes, "max_text_bytes": max_text_bytes,
                       "max_text_total_bytes": max_text_total_bytes, "max_reference_work": max_reference_work},
            "interpretation": "candidates and hints only; absence is not proof of safe removal"}


def make_plan(root: Path, quarantine: str, request: dict) -> dict:
    qrel = relative(quarantine)
    qpath = member(root, qrel)
    if not qpath.is_dir():
        raise Refused("quarantine must be an existing directory inside root")
    retained = request.get("retained")
    items = request.get("items")
    if not isinstance(retained, list) or not isinstance(items, list) or not items:
        raise Refused("request needs retained list and non-empty items list")
    preserved = []
    for row in retained:
        rel = relative(row["path"])
        if not isinstance(row.get("reason"), str) or not row["reason"].strip():
            raise Refused("retained reason required")
        member(root, rel)
        preserved.append({"path": rel, "reason": row["reason"]})
    plan_id = str(uuid.uuid4())
    planned = []
    for row in items:
        rel = relative(row["path"])
        if not isinstance(row.get("reason"), str) or not row["reason"].strip():
            raise Refused("item reason required")
        if overlaps(rel, qrel) or any(overlaps(rel, old["path"]) for old in planned):
            raise Refused("duplicate/overlapping candidate or quarantine")
        if any(overlaps(rel, keep["path"]) for keep in preserved):
            raise Refused(f"retained candidate refused: {rel}")
        source = member(root, rel)
        ident = identity(source)
        if ident["device"] != qpath.stat().st_dev:
            raise Refused("cross-volume quarantine refused")
        dest = f"{qrel}/{plan_id}/{rel}"
        target = member(root, dest, must_exist=False)
        if target.exists():
            raise Refused("quarantine target occupied")
        planned.append({"path": rel, "destination": dest, "identity": ident, "reason": row["reason"]})
    return {"schema_version": SCHEMA, "action": "isolate_regular_files", "plan_id": plan_id,
            "root": str(root), "root_identity": directory_identity(root), "quarantine": qrel,
            "quarantine_identity": directory_identity(qpath), "retained": preserved, "items": planned}


def validate_plan(plan: dict) -> Path:
    if plan.get("schema_version") != SCHEMA or plan.get("action") != "isolate_regular_files":
        raise Refused("unsupported plan")
    if str(uuid.UUID(plan["plan_id"])) != plan["plan_id"]:
        raise Refused("invalid plan id")
    root = root_path(plan["root"])
    if str(root) != plan["root"] or directory_identity(root) != plan["root_identity"]:
        raise Refused("root identity changed")
    qrel = relative(plan["quarantine"])
    qpath = member(root, qrel)
    if directory_identity(qpath) != plan["quarantine_identity"]:
        raise Refused("quarantine identity changed")
    items, kept = plan.get("items"), plan.get("retained")
    if not isinstance(items, list) or not items or not isinstance(kept, list):
        raise Refused("invalid plan lists")
    retained_paths = [relative(row["path"]) for row in kept]
    seen = []
    for row in items:
        rel = relative(row["path"])
        expected = f"{qrel}/{plan['plan_id']}/{rel}"
        if row.get("destination") != expected or overlaps(rel, qrel):
            raise Refused("destination does not match plan")
        if any(overlaps(rel, p) for p in seen + retained_paths):
            raise Refused("overlapping/retained plan entry")
        ident = row.get("identity", {})
        if (set(ident) != {"device", "inode", "size", "mtime_ns", "sha256"}
                or any(type(ident[k]) is not int or ident[k] < 0 for k in ("device", "inode", "size", "mtime_ns"))
                or not isinstance(ident["sha256"], str) or len(ident["sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in ident["sha256"])):
            raise Refused("invalid frozen file identity")
        seen.append(rel)
    return root


def same(path: Path, frozen: dict) -> bool:
    return identity(path) == frozen


def mkdirs(root: Path, path: Path) -> None:
    plain_path(path, must_exist=False)
    if not path.is_relative_to(root):
        raise Refused("mkdir escaped root")
    path.mkdir(parents=True, exist_ok=True)
    plain_path(path)


def move_noclobber(source: Path, target: Path, frozen: dict) -> None:
    plain_path(source)
    plain_path(target, must_exist=False)
    if target.exists() or not same(source, frozen):
        raise Refused("source changed or destination occupied")
    if os.name == "nt":
        os.rename(source, target)  # Windows rename refuses an existing target.
    else:
        os.link(source, target, follow_symlinks=False)  # exclusive creation
        if not same(source, frozen) or not same(target, frozen):
            raise Refused("source changed after link; preserve both for inspection")
        source.unlink()


def receipt_for(plan: dict, path: Path, authorization: str, *, restore=False) -> dict:
    if not authorization.strip():
        raise Refused("authorization reference required; it does not grant approval")
    if path.exists():
        receipt = load_json(path)
        if (receipt.get("schema_version") != SCHEMA or receipt.get("plan_digest") != digest_json(plan)
                or receipt.get("plan_id") != plan["plan_id"] or not isinstance(receipt.get("items"), list)
                or len(receipt["items"]) != len(plan["items"])):
            raise Refused("receipt does not bind this plan")
        for item, row in zip(receipt["items"], plan["items"]):
            if item.get("path") != row["path"] or item.get("status") not in {
                    "planned", "pending", "isolated", "changed", "failed", "restoring", "restored", "restore_conflict"}:
                raise Refused("invalid receipt item")
    elif restore:
        raise Refused("restore requires existing receipt")
    else:
        receipt = {"schema_version": SCHEMA, "plan_id": plan["plan_id"], "plan_digest": digest_json(plan),
                   "authorization_references": [], "items": [{"path": row["path"], "status": "planned"} for row in plan["items"]]}
        write_new(path, receipt)
    receipt["authorization_references"].append({"operation": "restore" if restore else "execute", "reference": authorization})
    save_receipt(path, receipt)
    return receipt


def act(plan: dict, receipt_path: str | Path, authorization: str, *, restore=False) -> dict:
    root = validate_plan(plan)
    receipt_path = plain_path(Path(receipt_path), must_exist=False)
    # Receipts are bookkeeping, never payload or a source file.
    if any(receipt_path == root.joinpath(*row["path"].split("/")) for row in plan["items"]):
        raise Refused("receipt overlaps source")
    qpath = member(root, plan["quarantine"])
    if receipt_path.is_relative_to(qpath):
        raise Refused("receipt may not be stored inside quarantine")
    receipt = receipt_for(plan, receipt_path, authorization, restore=restore)
    pairs = list(zip(plan["items"], receipt["items"]))
    if restore:
        pairs.reverse()
    for row, state in pairs:
        try:
            validate_root = root_path(plan["root"])
            if directory_identity(validate_root) != plan["root_identity"]:
                raise Refused("root identity changed")
            qnow = member(root, plan["quarantine"])
            if directory_identity(qnow) != plan["quarantine_identity"]:
                raise Refused("quarantine identity changed")
            src = member(root, row["path"], must_exist=False)
            dst = member(root, row["destination"], must_exist=False)
            frozen = row["identity"]
            source_exists, dest_exists = src.exists(), dst.exists()
            if restore:
                if state["status"] == "restored" and source_exists and not dest_exists and same(src, frozen):
                    continue
                if not dest_exists:
                    if state["status"] == "restoring" and source_exists and same(src, frozen):
                        state["status"] = "restored"
                    elif state["status"] in {"planned", "pending", "changed", "failed"} and source_exists and same(src, frozen):
                        state["status"] = "restored"  # never moved; original already safe
                    else:
                        raise Refused("missing quarantine payload or unverified original")
                elif source_exists:
                    state["status"] = "restore_conflict"
                    state["detail"] = "original path occupied; new file preserved"
                elif not same(dst, frozen):
                    state["status"] = "restore_conflict"
                    state["detail"] = "quarantine payload changed"
                else:
                    mkdirs(root, src.parent)
                    state["status"] = "restoring"
                    save_receipt(receipt_path, receipt)
                    move_noclobber(dst, src, frozen)
                    state["status"] = "restored"
            else:
                if state["status"] in {"restored", "restoring", "restore_conflict"}:
                    raise Refused("receipt has entered restore; do not isolate again")
                if dest_exists:
                    if not source_exists and state["status"] in {"pending", "isolated"} and same(dst, frozen):
                        state["status"] = "isolated"
                    else:
                        raise Refused("destination occupied or inconsistent partial move")
                elif state["status"] == "isolated":
                    raise Refused("isolated payload missing")
                elif not source_exists or not same(src, frozen):
                    state["status"] = "changed"
                    state["detail"] = "approved source changed/missing; item skipped"
                else:
                    mkdirs(root, dst.parent)
                    state["status"] = "pending"
                    save_receipt(receipt_path, receipt)
                    move_noclobber(src, dst, frozen)
                    state["status"] = "isolated"
            if state["status"] in {"isolated", "restored"}:
                state.pop("detail", None)
        except (OSError, Refused) as error:
            # Keep pending/restoring after uncertain move; the next run reconciles
            # actual source/destination identities rather than assuming rollback.
            if state["status"] not in {"pending", "restoring", "isolated", "restored"}:
                state["status"] = "failed"
            state["detail"] = str(error)
        save_receipt(receipt_path, receipt)
    expected = "restored" if restore else "isolated"
    ok = all(s["status"] == expected and not s.get("detail") for s in receipt["items"])
    return {"status": "ok" if ok else "partial", "receipt": str(receipt_path),
            "items": receipt["items"], "released_bytes": 0}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inv = sub.add_parser("inventory")
    inv.add_argument("--root", required=True)
    for flag, default in [("max-files", 1500), ("max-depth", 6), ("max-hash-bytes", 4194304),
                          ("max-text-bytes", 131072), ("max-text-total-bytes", 2097152),
                          ("max-reference-work", 8388608)]:
        inv.add_argument("--" + flag, type=int, default=default)
    pl = sub.add_parser("plan")
    for flag in ("root", "quarantine", "request", "output"):
        pl.add_argument("--" + flag, required=True)
    for command in ("execute", "restore"):
        action = sub.add_parser(command)
        for flag in ("plan", "receipt", "authorization-ref"):
            action.add_argument("--" + flag, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "inventory":
            result = inventory(root_path(args.root), args.max_files, args.max_depth, args.max_hash_bytes,
                               args.max_text_bytes, args.max_text_total_bytes, args.max_reference_work)
        elif args.command == "plan":
            result = make_plan(root_path(args.root), args.quarantine, load_json(args.request))
            output = plain_path(Path(args.output), must_exist=False)
            qpath = member(root_path(args.root), result["quarantine"])
            if output.is_relative_to(qpath) or any(
                    output == member(root_path(args.root), row["path"]) for row in result["items"]):
                raise Refused("plan output overlaps payload/quarantine")
            write_new(args.output, result)
        else:
            plan_source = plain_path(Path(args.plan))
            if Path(os.path.abspath(args.receipt)) == plan_source:
                raise Refused("receipt cannot overwrite plan")
            result = act(load_json(args.plan), args.receipt, args.authorization_ref, restore=args.command == "restore")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("status") == "partial" else 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "refused", "error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
