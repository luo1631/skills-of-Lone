"""OpenAI Responses Batch transport with durable reservations and recovery."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import uuid4

import api_budget as budget
from api_budget import BudgetError, Meter, Rejected, charge, digest, encode, load


TERMINAL = {"completed", "failed", "expired", "cancelled"}
ACTIVE = {"validating", "in_progress", "finalizing", "cancelling"}
REFUSED = {400, 401, 403, 404, 413, 422, 429}
TTL_SECONDS = 24 * 60 * 60
INPUT_TTL_SECONDS = 2 * TTL_SECONDS
COUNT_KEYS = ("model", "input", "instructions", "tools", "text", "reasoning")


def _api(endpoint, data=None, content_type="application/json", *, raw=False):
    # GET, and input counting, cannot launch or duplicate a billable inference.
    attempts = 4 if data is None or endpoint=="/responses/input_tokens" else 1
    for index in range(attempts):
        try:
            return _call_api(endpoint,data,content_type,raw=raw)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if index+1==attempts:
                raise
            time.sleep(2**index)


def _call_api(endpoint, data, content_type, *, raw):
    request = urllib.request.Request(budget.API + endpoint, data=data, headers={
        "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
        "Content-Type": content_type,
    })
    try:
        with urllib.request.urlopen(request, timeout=150) as response:
            value = response.read() if raw else json.load(response)
            return value, response.headers.get("x-request-id")
    except urllib.error.HTTPError as exc:
        try:
            error = json.load(exc)["error"]
        except (ValueError, TypeError, KeyError):
            error = {}
        raise Rejected(exc.code, error.get("code"), str(error.get("message", ""))[:600]) from None


def _write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    with temp.open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    temp.replace(path)


def _save(path: Path, value):
    _write(path, encode(value) + b"\n")


def _half(amount: int) -> int:
    # Sol divides exactly; round half a nanodollar up when metering Luna.
    return (amount + 1) // 2


def _identifier(value, prefix):
    if not isinstance(value, str) or not re.fullmatch(rf"{prefix}[-_][A-Za-z0-9_-]+", value):
        raise BudgetError(f"Invalid {prefix} identifier in Batch receipt")
    return value


def _upload(filename, data):
    boundary = uuid4().hex
    parts = []
    for key, value in (("purpose", "batch"), ("expires_after[anchor]", "created_at"),
                       ("expires_after[seconds]", str(INPUT_TTL_SECONDS))):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                  'Content-Type: application/jsonl\r\n\r\n').encode())
    parts.extend((data, f"\r\n--{boundary}--\r\n".encode()))
    return _api("/files", b"".join(parts), f"multipart/form-data; boundary={boundary}")


def _remote_match(endpoint, query, matches):
    query = {**query, "limit": 100}
    while True:
        page, _ = _api(endpoint + "?" + urllib.parse.urlencode(query))
        rows = page["data"]
        hits = [row for row in rows if matches(row)]
        if len(hits) > 1:
            raise BudgetError(f"Multiple remote resources match the unresolved {endpoint} request")
        if hits or not page.get("has_more"):
            return hits[0] if hits else None
        after = page.get("last_id") or (rows[-1]["id"] if rows else None)
        if not after or after == query.get("after"):
            raise BudgetError(f"Cannot continue remote {endpoint} pagination")
        query["after"] = after


class BatchMeter(Meter):
    def __init__(self, run, *, cap=None, poll_interval=8, capacity_wait=1800):
        super().__init__(run)
        self.cap = budget.CAP if cap is None else cap
        self.poll_interval = poll_interval
        self.capacity_wait = capacity_wait
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(calls)")}
            if "billing_route" not in columns:
                self.db.execute("ALTER TABLE calls ADD COLUMN billing_route TEXT NOT NULL DEFAULT 'standard'")
            if "batch_id" not in columns:
                self.db.execute("ALTER TABLE calls ADD COLUMN batch_id TEXT")

    def _judge_reserve(self, skill, slot):
        path = self.run / "matrix-plan.json"
        if not path.is_file():
            return 0
        protected = 0
        estimates = load(path)["judge_reserve_nusd"]
        for name, estimate in estimates.items():
            if name == skill and "four-blind" in slot:
                continue
            prior = self.db.execute(
                "SELECT 1 FROM calls WHERE skill=? AND instr(slot,'four-blind')>0 "
                "AND state IN ('pending','settled') LIMIT 1", (name,),
            ).fetchone()
            if prior is None:
                protected += estimate
        return protected

    def _prior(self, slot, identity):
        row = self.db.execute("SELECT * FROM calls WHERE slot=? AND state!='rejected' ORDER BY id DESC LIMIT 1", (slot,)).fetchone()
        if row is not None and (row["identity"] != identity or row["billing_route"] != "batch"):
            raise BudgetError(f"Existing paid or pending call differs from Batch request in {slot}")
        return row

    def _reserve(self, skill, slot, payload, identity):
        model = payload["model"]
        count_payload = {key: payload[key] for key in COUNT_KEYS if key in payload}
        measured, _ = _api("/responses/input_tokens", encode(count_payload))
        count = measured.get("input_tokens")
        if type(count) is not int or not 0 <= count < 270000:
            raise BudgetError("Invalid or long-context Batch input token count")
        limit = payload["max_output_tokens"]
        _normal, _read, write, output = budget.RATES[model]
        reserve = _half((count + 128) * write + limit * output)
        deadline = time.monotonic() + self.capacity_wait
        while True:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                prior = self._prior(slot, identity)
                if prior is not None:
                    return prior
                total = self.totals()
                protected = self._judge_reserve(skill, slot)
                minimum = total["paid"] + protected + reserve
                if minimum > self.cap:
                    raise BudgetError(f"Batch net balance insufficient in {slot}: need {reserve}, protect {protected}, paid {total['paid']}, cap {self.cap} nUSD")
                if minimum + total["held"] <= self.cap:
                    cursor = self.db.execute(
                        "INSERT INTO calls(slot,identity,skill,model,pre_count,max_output,reserve,state,billing_route) "
                        "VALUES (?,?,?,?,?,?,?,'pending','batch')", (slot, identity, skill, model, count, limit, reserve),
                    )
                    row_id = cursor.lastrowid
                    self.db.execute("UPDATE calls SET receipt=? WHERE id=?", (f"receipts/{row_id:04d}.json", row_id))
                    return self.db.execute("SELECT * FROM calls WHERE id=?", (row_id,)).fetchone()
            if time.monotonic() >= deadline:
                raise BudgetError(f"Batch capacity is held by unsettled reservations; deadline in {slot}")
            time.sleep(self.poll_interval)

    def _claim(self, path: Path, value) -> bool:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if path.is_file():
                return False
            _save(path, value)
            return True

    def _reject(self, row, message):
        with self.db:
            self.db.execute("UPDATE calls SET state='rejected',spent=0,error=? WHERE id=? AND state='pending'", (str(message), row["id"]))

    def _input_file(self, row, directory, payload, tag):
        receipt_path = directory / "upload-receipt.json"
        if receipt_path.is_file():
            return _identifier(load(receipt_path)["file"]["id"], "file")
        filename = f"synthetic-eval-{tag}.jsonl"
        record = {"custom_id": f"call-{row['id']}", "method": "POST", "url": "/v1/responses", "body": payload}
        data = encode(record) + b"\n"
        if not (directory / "input.jsonl").is_file():
            _write(directory / "input.jsonl", data)
        if self._claim(directory / "upload-started.json", {"filename": filename, "sha256": hashlib.sha256(data).hexdigest()}):
            try:
                file_info, request_id = _upload(filename, data)
            except Rejected as exc:
                if exc.status in REFUSED:
                    self._reject(row, exc)
                raise
        else:
            marker = load(directory / "upload-started.json")
            if marker["sha256"] != hashlib.sha256(data).hexdigest():
                raise BudgetError("Persisted Batch input identity differs")
            file_info = _remote_match("/files", {"purpose": "batch", "order": "desc"},
                                      lambda item: item.get("filename") == marker["filename"] and item.get("bytes") == len(data))
            request_id = None
            if file_info is None:
                raise BudgetError("Batch upload result unknown; reservation retained")
        file_id = _identifier(file_info["id"], "file")
        _save(receipt_path, {"request_id": request_id, "file": file_info})
        return file_id

    def _create(self, row, directory, file_id, tag):
        receipt_path = directory / "create-receipt.json"
        if receipt_path.is_file():
            created = load(receipt_path)["batch"]
        else:
            request = {
                "input_file_id": file_id, "endpoint": "/v1/responses", "completion_window": "24h",
                "metadata": {"harness_call": tag},
                "output_expires_after": {"anchor": "created_at", "seconds": TTL_SECONDS},
            }
            marker_path = directory / "create-started.json"
            if self._claim(marker_path, request):
                try:
                    created, request_id = _api("/batches", encode(request))
                except Rejected as exc:
                    if exc.status in REFUSED:
                        self._reject(row, exc)
                    raise
            else:
                marker = load(marker_path)
                created = _remote_match("/batches", {}, lambda item: (
                    item.get("input_file_id") == marker["input_file_id"]
                    and (item.get("metadata") or {}).get("harness_call") == marker["metadata"]["harness_call"]
                ))
                request_id = None
                if created is None:
                    raise BudgetError("Batch creation result unknown; reservation retained")
            _save(receipt_path, {"request_id": request_id, "batch": created})
        batch_id = _identifier(created["id"], "batch")
        if created.get("input_file_id") != file_id or created.get("endpoint") != "/v1/responses":
            raise BudgetError("Batch creation receipt references different inputs")
        with self.db:
            self.db.execute("UPDATE calls SET batch_id=? WHERE id=?", (batch_id, row["id"]))
        print(f"Batch submitted {row['slot']} {batch_id}", flush=True)
        return batch_id

    def _poll(self, batch_id, directory, slot):
        path = directory / "last-status.json"
        previous = load(path)["batch"] if path.is_file() else {}
        if previous.get("status") in TERMINAL:
            return previous
        deadline = time.monotonic() + TTL_SECONDS + 900
        delay = self.poll_interval
        while time.monotonic() < deadline:
            try:
                batch, request_id = _api(f"/batches/{batch_id}")
            except Rejected as exc:
                if exc.status not in {408, 429, 500, 502, 503, 504}:
                    raise
                time.sleep(delay)
                delay = min(60, delay * 1.5)
                continue
            except (TimeoutError, urllib.error.URLError):
                time.sleep(delay)
                delay = min(60, delay * 1.5)
                continue
            if batch.get("id") != batch_id or batch.get("endpoint") != "/v1/responses":
                raise BudgetError("Batch status does not match submitted job")
            status = batch.get("status")
            if status != previous.get("status"):
                print(f"Batch {status} {slot} {batch_id}", flush=True)
                delay = self.poll_interval
            else:
                delay = min(60, delay * 1.5)
            if batch != previous:
                _save(path, {"request_id": request_id, "batch": batch})
                previous = batch
            if status in TERMINAL:
                return batch
            if status not in ACTIVE:
                raise BudgetError(f"Unexpected Batch status {status}; reservation retained")
            time.sleep(delay)
        raise BudgetError("Batch polling deadline; reservation retained")

    def _collect(self, row, batch, directory):
        records = []
        for role in ("output", "error"):
            if not batch.get(f"{role}_file_id"):
                continue
            file_id = _identifier(batch[f"{role}_file_id"], "file")
            path = directory / f"{role}.jsonl"
            if not path.is_file():
                data, request_id = _api(f"/files/{file_id}/content", raw=True)
                _write(path, data)
                _save(directory / f"{role}-receipt.json", {"request_id": request_id, "file_id": file_id,
                                                          "sha256": hashlib.sha256(data).hexdigest()})
            records.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        if len(records) > 1 or any(record.get("custom_id") != f"call-{row['id']}" for record in records):
            raise BudgetError("Batch result contains unexpected request identities; reservation retained")
        record = records[0] if records else {}
        response = record.get("response") or {}
        body = response.get("body") or {}
        if body.get("usage") is not None:
            envelope = {"payload_sha256": row["identity"], "request_id": response.get("request_id"), "time": time.time(),
                        "billing_route": "batch", "batch_id": batch["id"], "response": body}
            _save(self.run / row["receipt"], envelope)
            return self.settle(row, envelope)
        error = record.get("error") or body.get("error") or {}
        known_unexecuted = error.get("code") in {"batch_expired", "batch_cancelled"} or response.get("status_code") in REFUSED
        rejected_job = batch["status"] == "failed" and (batch.get("request_counts") or {}).get("total") == 0
        if known_unexecuted or rejected_job:
            self._reject(row, error or batch.get("errors") or batch["status"])
            raise BudgetError(f"Batch rejected without inference in {row['slot']}: {error or batch.get('errors') or batch['status']}")
        raise BudgetError(f"Batch ended without known token usage in {row['slot']}; reservation retained")

    def settle(self, row, envelope):
        if envelope.get("payload_sha256") != row["identity"] or envelope.get("billing_route") != "batch" or envelope.get("batch_id") != row["batch_id"]:
            raise BudgetError("Batch receipt identity mismatch; reservation retained")
        response = envelope["response"]
        if response.get("service_tier") not in {None, "default", "standard", "batch"}:
            raise BudgetError("Unexpected service tier in Batch output; reservation retained")
        if not response.get("model", "").startswith(row["model"]):
            raise BudgetError("Unexpected billed model in Batch output; reservation retained")
        spent = _half(charge(row["model"], response["usage"]))
        with self.db:
            self.db.execute("UPDATE calls SET spent=?,state='settled',response_id=? WHERE id=?",
                            (spent, response.get("id"), row["id"]))
        if spent > row["reserve"]:
            raise BudgetError("Batch usage exceeded reservation; stop and reconcile")
        return response

    def request(self, skill, slot, payload):
        if payload.get("service_tier") not in {None, "default", "standard", "batch"} or payload.get("background") or payload.get("stream"):
            raise BudgetError("Batch accepts regular non-streaming Responses requests")
        if any(tool.get("type") != "function" for tool in payload.get("tools", [])):
            raise BudgetError("Batch meter supports only local function tools")
        if type(payload.get("max_output_tokens")) is not int or payload["max_output_tokens"] < 1:
            raise BudgetError("Batch requires an explicit output token limit")
        payload = {key: value for key, value in payload.items() if key != "service_tier"}
        identity = digest(payload)
        request_file = self.run / "requests" / (identity + ".json")
        if not request_file.is_file():
            _save(request_file, payload)
        row = self._prior(slot, identity)
        if row is None:
            row = self._reserve(skill, slot, payload, identity)
        receipt = self.run / row["receipt"]
        if receipt.is_file():
            return self.settle(row, load(receipt))
        directory = self.run / "batches" / f"{row['id']:04d}"
        tag = digest([str(self.run.resolve()), row["id"], identity])[:32]
        batch_id = row["batch_id"]
        if batch_id is None:
            file_id = self._input_file(row, directory, payload, tag)
            batch_id = self._create(row, directory, file_id, tag)
            row = self.db.execute("SELECT * FROM calls WHERE id=?", (row["id"],)).fetchone()
        batch = self._poll(_identifier(batch_id, "batch"), directory, slot)
        return self._collect(row, batch, directory)
