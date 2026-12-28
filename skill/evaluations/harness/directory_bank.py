"""Accept a Skill directory and preserve text deliveries from its paid receipts."""
from __future__ import annotations

import hashlib
from pathlib import Path, PureWindowsPath

from paired import content_manifest, file_hash
from response_protocol import strict_json
from skill_manifest import manifest_digest
from skillmd import MAX_NAME_LEN, NAME_RE, parse_frontmatter
from validate_evals import input_discovery_paths, validate_evals_json


VERSION = "directory-paired-v2"
CONTRACT = ('最终交付为 JSON 对象 {"answer":"给用户的答复", "files":[]}。'
            '如请求需要文本文件，在 files 中逐项给出 {"path":"交付目录内的相对路径", "content":"完整文本"}。'
            '运行器会在独立的交付目录原样保存文本文件。路径使用正斜杠。可只交文件或只交答复。')
RUNTIME_DIRS = ("scripts", "references", "assets", "agents")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}


def safe_relative(name):
    if not isinstance(name, str):
        raise ValueError("Expected a relative file path")
    parts = name.split("/")
    if (any(not part or part in {".", ".."} or part.endswith((" ", "."))
            or any(ord(char) < 32 or char in '<>:"\\|?*' for char in part)
            or PureWindowsPath(part).is_reserved() for part in parts)):
        raise ValueError(f"Invalid relative file path: {name!r}")
    return Path(*parts)


def local_path(root, name):
    path = root
    for part in (None, *safe_relative(name).parts):
        if part is not None:
            path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Symbolic link or junction in evaluation material: {path}")
    return path


def source_manifest(root):
    entry = local_path(root, "SKILL.md")
    if not entry.is_file():
        raise ValueError(f"Skill directory needs SKILL.md: {root}")
    fields, error = parse_frontmatter(entry.read_text(encoding="utf-8-sig"))
    name = fields.get("name", "")
    if (error or not NAME_RE.fullmatch(name) or len(name) > MAX_NAME_LEN
            or name != root.name or not fields.get("description")):
        raise ValueError(f"SKILL.md needs a valid name matching its directory and a description: {root}")
    files = {"SKILL.md": file_hash(entry)}
    for folder in RUNTIME_DIRS:
        path = local_path(root, folder)
        if path.exists():
            files.update({f"{folder}/{key}": value for key, value in content_manifest(path, "runtime")["files"].items()})
    return {"schema_version": 1, "profile": "runtime", "files": files,
            "digest": manifest_digest(files), "excluded": []}


def catalog(root):
    manifest = source_manifest(root)
    bank = local_path(root, "evals/evals.json")
    errors, _ = validate_evals_json(bank, skill_name=root.name)
    if errors:
        raise ValueError("Invalid Skill evaluation cases:\n" + "\n".join(errors))
    raw = bank.read_bytes()
    document = strict_json(raw.decode("utf-8"))
    items = sorted(document["evals"], key=lambda item: (item.get("difficulty") or "", item["id"])) if document.get("suite") == "a-e" else document["evals"]
    if any(item["id"] <= 0 for item in items):
        raise ValueError("Directory cases require positive IDs")
    return items, manifest, hashlib.sha256(raw).hexdigest()


def input_paths(root, item, manifest):
    paths, images = {}, []
    for value in item.get("files", []):
        name = Path(value).as_posix()
        path = local_path(root, name)
        raw = path.read_bytes()
        suffix = path.suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            signature = b"\x89PNG\r\n\x1a\n" if suffix == ".png" else b"\xff\xd8\xff"
            if not raw.startswith(signature):
                raise ValueError(f"Image extension does not match bytes: {name}")
            images.append(name)
        elif b"\x00" in raw:
            raise ValueError(f"Directory evaluation accepts UTF-8 or PNG/JPEG inputs: {name}")
        else:
            try:
                raw.decode("utf-8-sig")
            except UnicodeError as exc:
                raise ValueError(f"Directory evaluation accepts UTF-8 or PNG/JPEG inputs: {name}") from exc
        if name.casefold() in {p.casefold() for p in paths}:
            raise ValueError(f"Duplicate input path: {name}")
        paths[name] = hashlib.sha256(raw).hexdigest()
    references = [Path(value).as_posix() for value in item.get("reference_files", [])]
    for name in references:
        if name not in manifest["files"]:
            raise ValueError(f"Reference outside the frozen Skill resources: {name}")
        local_path(root, name).read_text(encoding="utf-8-sig")
    discovery = input_discovery_paths(item)
    if item.get("requires_tools") is True and not discovery:
        raise ValueError("Directory execution provides frozen-file reads and text delivery. Tool-dependent cases need a matching execution adapter.")
    if discovery:
        folder, entries = discovery
        discovery = {"root": folder.as_posix(), "entrypoints": [p.as_posix() for p in entries]}
        if any(name not in {(folder / p).as_posix() for p in entries} for name in images):
            raise ValueError("Images must be available at a discovery entrypoint")
    return paths, images, references, discovery


def delivery_files(answer):
    if answer.keys() != {"answer", "files"} or not isinstance(answer["answer"], str) or not isinstance(answer["files"], list):
        raise ValueError("Delivery needs answer text and a list of files")
    names, parents, files = set(), {}, {}
    for entry in answer["files"]:
        if (not isinstance(entry, dict) or entry.keys() != {"path", "content"}
                or not isinstance(entry["content"], str) or "\x00" in entry["content"]):
            raise ValueError("Each file needs a path and text content")
        name = safe_relative(entry["path"]).as_posix()
        key = name.casefold()
        if key in names:
            raise ValueError(f"Repeated output path: {name}")
        names.add(key)
        for parent in Path(name).parents:
            normalized = parent.as_posix()
            if parents.setdefault(normalized.casefold(), normalized) != normalized:
                raise ValueError(f"Inconsistent output directory capitalization: {name}")
        files[name] = entry["content"].encode("utf-8")
    if names & parents.keys():
        raise ValueError("Output paths collide with an output directory")
    if not answer["answer"].strip() and not files:
        raise ValueError("No text or file was delivered")
    return files


def verify_delivery(out, answer, status, *, write=False):
    """Verify the transport separately from the business requirements."""
    files = delivery_files(answer) if status == "ok" else {}
    root = out / "artifacts"
    for name, raw in files.items():
        path = local_path(root, name)
        if write and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = local_path(out, ".artifact-" + hashlib.sha256(name.encode("utf-8")).hexdigest() + ".tmp")
            temporary.write_bytes(raw)
            temporary.replace(path)
        if not path.is_file() or path.read_bytes() != raw:
            raise ValueError(f"Text artifact differs from paid delivery: {name}")
    if root.is_symlink() or root.is_junction() or (root.exists() and not root.is_dir()):
        raise ValueError("Invalid directory for evaluation artifacts")
    if {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() or p.is_symlink() or p.is_junction()} != files.keys():
        raise ValueError("Unexpected files in the delivery artifacts")
    return {"checks": {}, "critical": [] if status == "ok" else [status],
            "evidence": {"status": status, "artifacts": {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}}, "images": []}
