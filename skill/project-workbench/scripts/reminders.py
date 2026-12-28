"""Route scoped reminders and compact reusable acknowledgement state. JSON in/out."""
import hashlib
import json
import sys
import time


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def natural(value):
    return type(value) is int and value >= 0


def classify(item, now):
    """The caller supplies applicability and evidence versions. Never establish truth here."""
    status = item["status"]
    if status in ("closed", "superseded"):
        return None
    if status in ("conflict", "unverified"):
        return status
    if not text(item.get("basis")) or not text(item.get("observed")):
        return "missing_evidence"
    if item["basis"] != item["observed"]:
        return "basis_changed"
    if item.get("review_at") is not None and now >= item["review_at"]:
        return "review_due"
    return status


def refresh(request, *, now=None):
    now = int(time.time()) if now is None else now
    require(natural(now) and isinstance(request, dict), "invalid time or input")
    require(request.get("complete") is True, "incomplete snapshot: keep old state, recheck sources")
    audience = request["audience"]
    require(text(audience), "missing audience")
    for field in ("quiet_s", "sweep_s", "limit"):
        require(natural(request[field]) and request[field] > 0, "invalid " + field)
    require(isinstance(request["topics"], list) and all(map(text, request["topics"])), "invalid topics")
    topics = set(request["topics"])
    ack = request.get("ack", {})
    require(isinstance(ack, dict) and all(text(k) and natural(t) and t <= now for k, t in ack.items()),
            "ack must map tokens to actual reception times")
    force = request.get("force", False)
    review = request.get("review", False)
    require(type(force) is bool and type(review) is bool, "invalid mode")
    require(not review or (not ack and not force), "read-only review cannot acknowledge or sweep")

    state = request.get("state", {"audience": audience, "last_sweep": 0, "seen": {}})
    require(isinstance(state, dict) and state["audience"] == audience, "wrong audience")
    last, seen = state["last_sweep"], state["seen"]
    resume = state.get("resume")
    require(resume is None or text(resume), "invalid cursor")
    require(natural(last) and last <= now and isinstance(seen, dict), "invalid state or clock")
    for key, entry in seen.items():
        require(text(key) and isinstance(entry, dict) and text(entry["token"])
                and natural(entry["at"]) and entry["at"] <= now, "invalid receipt or clock")
    sweep = force or not last or now - last >= request["sweep_s"]

    items = {}
    require(isinstance(request["items"], list), "invalid snapshot")
    for item in request["items"]:
        require(isinstance(item, dict), "invalid item")
        for field in ("id", "topic", "source", "status"):
            require(text(item[field]), "invalid " + field)
        require(item["status"] in ("decision", "question", "closed", "superseded",
                                   "conflict", "unverified"), "unknown status")
        for field in ("basis", "observed"):
            require(item.get(field) is None or text(item[field]), "invalid " + field)
        require(item.get("review_at") is None or natural(item["review_at"]), "invalid review_at")
        key = item["id"]
        require(key not in items or items[key] == item, "ambiguous id: reconcile before replacing state")
        items[key] = item

    # Recompute validity on every read, even when compaction is not due.
    receipts = {} if sweep else dict(seen)
    queue, muted, accepted = [], 0, set()
    for key, item in items.items():
        reason = classify(item, now)
        if reason is None:
            receipts.pop(key, None)
            continue
        notice = {"id": key, "source": item["source"], "topic": item["topic"], "reason": reason}
        if reason in ("decision", "question"):
            require(text(item.get("check")), "missing check")
            notice["check"] = item["check"]
        if review:
            if item["topic"] in topics:
                queue.append(notice)
            continue
        # Changing a subject, its evidence, or the kind of alert bypasses a prior mute.
        identity = [audience, notice, item.get("basis"), item.get("observed"), item.get("review_at")]
        token = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        prior = seen.get(key)
        if prior and prior["token"] != token:
            receipts.pop(key, None)
            prior = None
        quiet = prior and now - prior["at"] < request["quiet_s"]
        if token in ack and now - ack[token] < request["quiet_s"]:
            accepted.add(token)
            if not quiet:
                prior = {"token": token, "at": ack[token]}
                quiet = True
        if quiet:
            receipts[key] = prior
        if item["topic"] not in topics:
            continue
        if quiet:
            muted += 1
        else:
            queue.append(dict(notice, token=token))

    if review:
        return {"review": queue}

    # One cursor per handover stream. Late receipts cannot keep the tail hidden.
    limit = request["limit"]
    start = next((i for i, notice in enumerate(queue) if notice["id"] == resume), 0)
    queue = queue[start:] + queue[:start]
    updated = {"audience": audience, "last_sweep": now if sweep else last, "seen": receipts}
    if len(queue) > limit:
        updated["resume"] = queue[limit]["id"]
    elif resume in items and items[resume]["topic"] not in topics and classify(items[resume], now):
        updated["resume"] = resume
    return {
        "notices": queue[:limit], "more": max(0, len(queue) - limit),
        "muted": muted, "ignored_ack": len(ack) - len(accepted),
        "swept": sweep, "removed": len(seen.keys() - receipts.keys()),
        "state": updated,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(refresh(json.loads(sys.stdin.buffer.read())), sort_keys=True))
    except (KeyError, ValueError, TypeError) as exc:
        print("No update. Keep previous state and verify input:", exc, file=sys.stderr)
        sys.exit(2)
