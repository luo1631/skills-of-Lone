"""Frozen input delivery shared by the bank and independent-demand runners."""
import base64
import json
import shutil

from paired import file_hash


def copy_frozen(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copyfile(src, dest)
    if file_hash(src) != file_hash(dest):
        raise ValueError(f"Frozen input differs: {dest}")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def text_part(value):
    return {"type": "input_text", "text": value}


def image_part(path):
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    return {"type": "input_image", "detail": "high", "image_url": f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")}


def read(path, start=0, length=6000):
    raw = path.read_bytes()
    try:
        value = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return {"bytes": len(raw), "sha256": file_hash(path)}
    if "\x00" in value:
        return {"bytes": len(raw), "sha256": file_hash(path)}
    return {"text": value[start:start+length], "start": start, "length": len(value)}


def material_path(value):
    """Map the displayed citation prefix to a fixture key for an allowlist check."""
    return value.replace("\\", "/").removeprefix("inputs/") if isinstance(value, str) else None


def read_events(out_dir, paths):
    visible = ["inputs/" + path for path in paths]
    if not visible:
        return []
    return [{"tool": "read_material", "args": {"paths": visible, "start": 0},
             "result": {shown: read(out_dir / "input" / canonical) for shown, canonical in zip(visible, paths, strict=True)}}]


def successful_read(out_dir, path, body):
    trace = out_dir / "execution.json"
    if not trace.is_file():
        return False
    name = "inputs/" + path
    pages = []
    total = None
    for event in json.loads(trace.read_text(encoding="utf-8")).get("events", []):
        if not isinstance(event, dict) or event.get("tool") != "read_material":
            continue
        result = event.get("result")
        record = result.get(name) if isinstance(result, dict) else None
        if not isinstance(record, dict) or "text" not in record:
            continue
        start, length, text = record.get("start"), record.get("length"), record["text"]
        if (type(start) is not int or start < 0 or type(length) is not int or length < 0
                or not isinstance(text, str) or (text and start + len(text) > length)
                or (total is not None and length != total)):
            return False
        total = length
        if text or (start == 0 and length == 0):
            pages.append((start, text))

    # Tool offsets use the original decoded text. Normalize only after joining,
    # since CRLF can straddle two pages and count as two positions.
    joined = ""
    for start, text in sorted(pages, key=lambda page: page[0]):
        if start > len(joined):
            return False
        overlap = min(len(text), len(joined) - start)
        if joined[start:start + overlap] != text[:overlap]:
            return False
        joined += text[overlap:]
    return bool(pages) and len(joined) == total and joined.replace("\r\n", "\n") == body.replace("\r\n", "\n")


def business_inputs(case, root, *, judge=False, page_chars=6000):
    paths = case["material_order"] if judge else case["initial_paths"]
    paths = [n for n in paths if n not in case["images"]] + [n for n in case["images"] if n in paths]
    content = [text_part(case["prompt"] + "\n" + "\n".join(case["preconditions"]) + "\n交付接口\n" + case["contract"])]
    for name in paths:
        content.append(text_part("inputs/" + name))
        if name in case["images"]:
            content.append(image_part(root / name))
        elif judge or not case["discovery"] or name in case["initial_paths"]:
            # Preserve original fixture bytes; long text can be paged by actors.
            record = read(root / name, length=14000 if judge else page_chars)
            if judge and "text" in record and record["length"] > len(record["text"]):
                record = read(root / name, length=record["length"])
            content.append(text_part(compact(record)))
    return content


