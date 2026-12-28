"""Read provider JSON without accepting ambiguous keys or nonfinite values."""
import json


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def strict_json(text):
    value = json.loads(text, object_pairs_hook=unique_keys)
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return value


def answer_from(response):
    text = "".join(part["text"] for item in response["output"] if item["type"] == "message"
                   for part in item.get("content", ()) if part["type"] == "output_text")
    if not text.strip():
        return {}, "empty"
    try:
        answer = strict_json(text)
        if isinstance(answer, dict):
            return answer, "ok" if answer else "empty"
    except (ValueError, RecursionError):
        pass
    return {"_unstructured_output": text}, "invalid_json_object"
