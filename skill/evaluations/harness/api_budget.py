"""Metered Standard Responses requests. All monetary integers are billionths of a USD."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path

LUNA = "gpt-6-luna"
SOL = "gpt-6.2-sol"
CAP = 700_000_000
# Ordinary input, cached read, 30-minute cache write, output (includes reasoning).
RATES = {LUNA: (100, 10, 125, 500), SOL: (2000, 100, 2500, 10000)}
API = "https://api.openai.com/v1"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class BudgetError(RuntimeError):
    pass


class Rejected(RuntimeError):
    def __init__(self, status, code, message):
        super().__init__(f"HTTP {status} {code}: {message}")
        self.status = status


def post(endpoint, payload):
    request = urllib.request.Request(API + endpoint, data=encode(payload), headers={
        "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(request, timeout=150) as result:
            data = json.load(result)
            return data, result.headers.get("x-request-id")
    except urllib.error.HTTPError as exc:
        try:
            err = json.load(exc)["error"]
        except (ValueError, TypeError, KeyError):
            err = {}
        raise Rejected(exc.code, err.get("code"), str(err.get("message", ""))[:600]) from None


def charge(model, usage):
    normal, read, write, output = RATES[model]
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens", 0)
    written = details.get("cache_write_tokens", 0)
    if (details.get("cache_write_tokens_details") or {}).get("ttl_12h_tokens", 0):
        raise BudgetError("Unexpected 12h cache write; reconcile billing before continuing")
    it, ot = usage["input_tokens"], usage["output_tokens"]
    if any(type(v) is not int or v < 0 for v in (it, ot, cached, written)) or cached + written > it:
        raise ValueError("Invalid usage split")
    return (it-cached-written)*normal + cached*read + written*write + ot*output


class Meter:
    def __init__(self, run):
        self.run = Path(run)
        self.run.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.run / "costs.sqlite", timeout=60)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY, slot TEXT, identity TEXT, skill TEXT, model TEXT,
                pre_count INTEGER, max_output INTEGER, reserve INTEGER, spent INTEGER,
                state TEXT, response_id TEXT, receipt TEXT, error TEXT,
                billing_route TEXT NOT NULL DEFAULT 'standard', batch_id TEXT)""")

    def totals(self):
        return self.db.execute("""SELECT coalesce(sum(spent),0) AS paid,
          coalesce(sum(CASE WHEN state='pending' THEN reserve ELSE 0 END),0) AS held
          FROM calls""").fetchone()

    def other_work(self, skill, slot):
        """Protect the first attempt of unfinished cases and the current case's remaining roles."""
        plan_file = self.run / "plan.json"
        if not plan_file.is_file():
            return 0
        plan = load(plan_file)
        protected = 0
        for name, allowance in plan.get("allowances_nusd", {}).items():
            if name == skill or (self.run/"cases"/name/"result.json").exists():
                continue
            committed, = self.db.execute("SELECT coalesce(sum(coalesce(spent,reserve)),0) FROM calls WHERE skill=?",(name,)).fetchone()
            protected += max(0, allowance-committed)
        if "/judge/" not in slot:
            protected += plan["judge_floor_nusd"][skill]
        return protected

    def settle(self, row, envelope):
        if envelope.get("payload_sha256") != row["identity"]:
            raise BudgetError("Receipt identity mismatch")
        response = envelope["response"]
        if response.get("service_tier") not in (None, "default", "standard"):
            raise BudgetError("Unexpected service tier; reservation retained")
        if not response.get("model","").startswith(row["model"]):
            raise BudgetError("Unexpected billed model; reservation retained")
        spent = charge(row["model"], response["usage"])
        with self.db:
            self.db.execute("UPDATE calls SET spent=?,state='settled',response_id=? WHERE id=?",
                            (spent, response.get("id"), row["id"]))
        if spent > row["reserve"]:
            raise BudgetError("Provider usage exceeded preflight reservation; inspect before continuing")
        return response

    def request(self, skill, slot, payload):
        model = payload["model"]
        identity = digest(payload)
        request_file=self.run/"requests"/(identity+".json")
        if not request_file.is_file():
            save(request_file,payload)
        prior = self.db.execute("SELECT * FROM calls WHERE slot=? ORDER BY id DESC LIMIT 1",(slot,)).fetchone()
        if prior and prior["state"] != "rejected":
            if prior["identity"] != identity:
                raise BudgetError("Existing request has different input in " + slot)
            receipt = self.run / prior["receipt"]
            if not receipt.is_file():
                raise BudgetError("Unresolved paid attempt; reservation retained for " + slot)
            return self.settle(prior, load(receipt))
        # The count endpoint sees exactly the input, including tool schemas and images.
        count_body = {k:payload[k] for k in ("model","input","instructions","tools","text","reasoning") if k in payload}
        measured, _ = post("/responses/input_tokens", count_body)
        count = measured.get("input_tokens")
        if type(count) is not int or not 0 <= count < 270000:
            raise BudgetError("Invalid or long-context token count")
        limit = payload["max_output_tokens"]
        # Margin for tokenizer/accounting overhead. No hosted paid tools are enabled.
        reserve = (count + 128) * RATES[model][2] + limit * RATES[model][3]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            total = self.totals()
            if total["paid"] + total["held"] + reserve + self.other_work(skill,slot) > getattr(self, "cap", CAP):
                raise BudgetError("Round limit would be exceeded")
            active = self.db.execute("SELECT 1 FROM calls WHERE slot=? AND state!='rejected'",(slot,)).fetchone()
            if active:
                raise BudgetError("Concurrent attempt in slot " + slot)
            cursor = self.db.execute("""INSERT INTO calls(slot,identity,skill,model,pre_count,max_output,reserve,state)
              VALUES (?,?,?,?,?,?,?,'pending')""",(slot,identity,skill,model,count,limit,reserve))
            idx = cursor.lastrowid
            receipt = f"receipts/{idx:04d}.json"
            self.db.execute("UPDATE calls SET receipt=? WHERE id=?",(receipt,idx))
        try:
            data, request_id = post("/responses", payload)
        except Rejected as exc:
            # An explicit invalid/auth/quota/rate-limit request was refused before generation.
            if exc.status in (400,401,403,404,413,422,429):
                with self.db:
                    self.db.execute("UPDATE calls SET state='rejected',spent=0,error=? WHERE id=?", (str(exc),idx))
            raise
        envelope = {"request_id":request_id,"time":time.time(),"payload_sha256":identity,"response":data}
        save(self.run / receipt, envelope)
        row = self.db.execute("SELECT * FROM calls WHERE id=?",(idx,)).fetchone()
        return self.settle(row,envelope)
