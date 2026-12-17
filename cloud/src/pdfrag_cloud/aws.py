"""The AWS side: the DynamoDB table pdf-rag-jobs (also the job queue) and the site bucket.

One class for the API Lambda and the home worker, from roman's cloud/aws.py. boto3 only.
Table layout (public-search-v2 §2):

- job items: id = UUIDv7 (also the request_id for server-search). GSI "dispatch-lease"
  (dispatch, lease_until), KEYS_ONLY and sparse: an item is in it only while "dispatch"
  exists (queued or running). Classes "o" (owner), "m" (member), "a" (anonymous), polled
  in that order. A worker queries dispatch = c AND lease_until < now: queued jobs
  (lease_until = created) and running jobs whose worker stopped renewing the lease.
- fencing: the claim adds 1 to "attempts" and returns it; every later write of that run has
  the condition status = running AND worker = me AND attempts = mine.
- quota counters: id = "q#<tier>#<s|p>#<who>#<YYYY-MM-DD>", attribute n, ttl.
- queue counters: "a#queue" (members + anonymous, cap 20) and "a#owner" (owner reserve, 10).
  Raised in the submit transaction; lowered in the transaction that ends the job.
- page de-duplication: "pj#<doc>#<page>#<w>" -> the job that makes that page and the caller
  that paid for it ("owner"; short ttl). That caller does not pay again for its retries.
- worker heartbeats: id = "workers", map attribute w: {name: {...}}.
- TTL ("ttl") only on final jobs and counters: a waiting job never expires.
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from . import jobs

log = logging.getLogger("pdfrag_cloud.aws")

DISPATCH_INDEX = "dispatch-lease"
LEASE_S = 60
MAX_ATTEMPTS = 3
PAGE_POINTER_S = 60
# Parallel requests of one caller change the same counter items. DynamoDB then cancels a
# transaction with TransactionConflict (or refuses an UpdateItem with TransactionConflictException).
# Retry with a short jitter; after the last try the API answers 503 busy (finding 16).
CONFLICT_TRIES = 3
CONFLICT_JITTER_S = (0.05, 0.2)
# The worker's finish() changes the same hot counter (a#queue) as every submit. It holds no Lambda
# and its result is already paid for, so it tries longer (limits v2 test T2/T4, 2026-12-17: 4 jobs
# lost to one conflict each).
FINISH_CONFLICT_TRIES = 8


Conflict = jobs.Conflict  # raised after CONFLICT_TRIES tries; nothing was written


def _dec(v):
    if isinstance(v, float):
        return Decimal(repr(v))
    if isinstance(v, dict):
        return {k: _dec(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_dec(x) for x in v]
    return v


def _undec(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, dict):
        return {k: _undec(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_undec(x) for x in v]
    return v


def _cond_failed(e: ClientError) -> bool:
    return e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _tx_codes(e: ClientError) -> list:
    if e.response.get("Error", {}).get("Code") != "TransactionCanceledException":
        raise e
    return [r.get("Code") for r in e.response.get("CancellationReasons") or []]


def _log_conflict(op: str, attempt: int, tries: int) -> None:
    """One line per conflict on a counter (limits v3 §5: measure the rate before the counter is
    sharded). Logs Insights: filter conflict = "tx" | stats count() by op, final"""
    log.warning(json.dumps({"conflict": "tx", "op": op, "try": attempt + 1, "final": attempt + 1 >= tries},
                           separators=(",", ":")))


def _conflict_pause(attempt: int, op: str = "submit") -> None:
    """After a conflict: sleep and return when another try is left, else raise Conflict."""
    _log_conflict(op, attempt, CONFLICT_TRIES)
    if attempt + 1 >= CONFLICT_TRIES:
        raise Conflict()
    time.sleep(random.uniform(*CONFLICT_JITTER_S))


class Cloud:
    def __init__(self, table: str | None = None, bucket: str | None = None, region: str | None = None,
                 session: boto3.Session | None = None, client_config=None):
        """client_config: the worker passes timeouts, retries and account_id_endpoint_mode="disabled"
        (the endpoint stays dynamodb.<region>.amazonaws.com, inside the LAB firewall's DYNAMODB ranges)."""
        self.table_name = table or os.environ["PDF_RAG_JOBS_TABLE"]
        self.bucket = bucket or os.environ["PDF_RAG_SITE_BUCKET"]
        s = session or boto3.Session(region_name=region or os.environ.get("AWS_REGION", "us-east-1"))
        kw = {"config": client_config} if client_config is not None else {}
        self.table = s.resource("dynamodb", **kw).Table(self.table_name)
        self.ddb = self.table.meta.client
        self.s3 = s.client("s3", **kw)

    # --- API side ---------------------------------------------------------------------------
    def _count(self, key: str, limit: int, ttl: int | None) -> dict:
        expr, names, vals = "ADD n :one", {}, {":one": 1, ":lim": limit, ":zero": 0}
        if ttl is not None:
            expr += " SET #ttl = :ttl"
            names["#ttl"] = "ttl"
            vals[":ttl"] = ttl
        u = {"TableName": self.table_name, "Key": {"id": key}, "UpdateExpression": expr,
             # A limit of 0 refuses the first unit too (no counter item yet).
             "ConditionExpression": "(attribute_not_exists(n) AND :lim > :zero) OR n < :lim",
             "ExpressionAttributeValues": vals}
        if names:
            u["ExpressionAttributeNames"] = names
        return {"Update": u}

    def count_only(self, quota: tuple[str, int], now: float) -> bool:
        """Count one unit on a quota counter without a job (a page that is already in S3).
        False: the limit is reached. Conflict: still a transaction conflict after the retries."""
        u = self._count(quota[0], quota[1], int(now + jobs.COUNTER_TTL_S))["Update"]
        for attempt in range(CONFLICT_TRIES):
            try:
                self.table.update_item(**{k: v for k, v in u.items() if k != "TableName"})
                return True
            except ClientError as e:
                if _cond_failed(e):
                    return False
                if e.response.get("Error", {}).get("Code") != "TransactionConflictException":
                    raise
                _conflict_pause(attempt, "count")
        raise Conflict()  # not reached: _conflict_pause raises at the last try

    def submit(self, item: dict, quota: tuple[str, int], queue: tuple[str, int], now: float,
               page_pointer: str | None = None, terms: str | None = None) -> str:
        """In one transaction: one unit on the quota counter, one slot on the queue counter, the job,
        (page jobs) the de-duplication pointer with the paying caller (item["owner"]), and (a
        signed-in search with a new acceptance) the account's search-terms record `terms`.
        Returns "ok", "quota", "queue" or "pointer"; nothing is written unless "ok". Conflict:
        still a transaction conflict after the retries (nothing written)."""
        tx = [self._count(quota[0], quota[1], int(now + jobs.COUNTER_TTL_S)),
              self._count(queue[0], queue[1], None),
              {"Put": {"TableName": self.table_name, "Item": _dec(item), "ConditionExpression": "attribute_not_exists(id)"}}]
        if page_pointer:
            tx.append({"Put": {"TableName": self.table_name,
                               "Item": {"id": page_pointer, "job": item["id"], "owner": item["owner"],
                                        "ttl": int(now + PAGE_POINTER_S)},
                               "ConditionExpression": "attribute_not_exists(id) OR #ttl < :now",
                               "ExpressionAttributeNames": {"#ttl": "ttl"},
                               "ExpressionAttributeValues": {":now": int(now)}}})
        if terms:
            # An update with no condition: it never refuses the search, and if_not_exists keeps the
            # time of the first acceptance (two first searches at once, a later write). Last after
            # the conditional items, so the positions of the condition codes below stay the same.
            tx.append({"Update": {"TableName": self.table_name,
                                  "Key": {"id": jobs.terms_key(item["owner"], terms)},
                                  "UpdateExpression": "SET accepted_at = if_not_exists(accepted_at, :now), "
                                                      "version = :v",
                                  "ExpressionAttributeValues": {":now": _dec(now), ":v": terms}}})
        for attempt in range(CONFLICT_TRIES):
            try:
                self.ddb.transact_write_items(TransactItems=tx)
                return "ok"
            except ClientError as e:
                codes = _tx_codes(e)
                for i, name in enumerate(("quota", "queue", "job", "pointer")):
                    if len(codes) > i and codes[i] == "ConditionalCheckFailed":
                        if name == "job":
                            raise
                        return name
                if "TransactionConflict" not in codes:
                    raise
                _conflict_pause(attempt)
        raise Conflict()  # not reached: _conflict_pause raises at the last try

    def terms_accepted(self, owner: str, version: str) -> bool:
        """True when the signed-in account accepted this search-terms version (plan search-terms-v1 S1)."""
        r = self.table.get_item(Key={"id": jobs.terms_key(owner, version)}, ConsistentRead=True).get("Item")
        return r is not None

    def counter(self, key: str) -> int:
        r = self.table.get_item(Key={"id": key}, ConsistentRead=True).get("Item") or {}
        return int(r.get("n", 0))

    def get_job(self, jid: str) -> dict | None:
        r = self.table.get_item(Key={"id": jid}, ConsistentRead=True).get("Item")
        return _undec(r) if r else None

    def page_pointer(self, key: str, now: float) -> dict | None:
        """The live pointer {"job", "owner"} (owner: the caller that paid; absent on old items)."""
        r = self.table.get_item(Key={"id": key}, ConsistentRead=True).get("Item")
        if r and int(r.get("ttl", 0)) >= now:
            return {"job": r.get("job"), "owner": r.get("owner")}
        return None

    def workers(self) -> dict:
        it = self.table.get_item(Key={"id": "workers"}).get("Item") or {}
        return _undec(it.get("w", {}))

    def page_exists(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    # --- worker side --------------------------------------------------------------------------
    def poll(self, now: float, limit: int = 10) -> list[str]:
        """Claimable job ids of the first class (o, m, a) that has any. Eventually consistent;
        the claim decides."""
        for k in jobs.DISPATCH_ORDER:
            r = self.table.query(IndexName=DISPATCH_INDEX, Limit=limit,
                                 KeyConditionExpression=Key("dispatch").eq(k) & Key("lease_until").lt(_dec(now)))
            ids = [i["id"] for i in r.get("Items", [])]
            if ids:
                return ids
        return []

    def claim(self, jid: str, worker: str, now: float, lease_s: float = LEASE_S) -> dict | None:
        """Take a job (queued, or running with an expired lease). Adds 1 to attempts (the fencing
        token). The new item, or None when another worker was first or the job changed."""
        try:
            r = self.table.update_item(
                Key={"id": jid},
                UpdateExpression="SET #s = :r, worker = :w, started = if_not_exists(started, :t), "
                                 "lease_until = :lease ADD attempts :one",
                ConditionExpression="attribute_exists(dispatch) AND lease_until < :t AND (#s = :q OR #s = :r)",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":r": "running", ":q": "queued", ":w": worker, ":t": _dec(now),
                                           ":lease": _dec(now + lease_s), ":one": 1},
                ReturnValues="ALL_NEW")
            return _undec(r["Attributes"])
        except ClientError as e:
            if _cond_failed(e):
                return None
            raise

    def _fenced(self, worker: str, attempt: int) -> tuple[str, dict, dict]:
        return ("#s = :running AND worker = :w AND attempts = :a", {"#s": "status"},
                {":running": "running", ":w": worker, ":a": attempt})

    def renew(self, jid: str, worker: str, attempt: int, now: float, lease_s: float = LEASE_S) -> bool:
        cond, names, vals = self._fenced(worker, attempt)
        try:
            self.table.update_item(Key={"id": jid}, UpdateExpression="SET lease_until = :lease",
                                   ConditionExpression=cond, ExpressionAttributeNames=names,
                                   ExpressionAttributeValues={**vals, ":lease": _dec(now + lease_s)})
            return True
        except ClientError as e:
            if _cond_failed(e):
                return False
            raise

    def requeue(self, jid: str, worker: str, attempt: int, now: float, delay_s: float) -> bool:
        """Back to the queue with no attempt penalty (server-search busy or down). Fenced."""
        cond, names, vals = self._fenced(worker, attempt)
        try:
            self.table.update_item(Key={"id": jid},
                                   UpdateExpression="SET #s = :q, lease_until = :l REMOVE worker ADD attempts :m",
                                   ConditionExpression=cond, ExpressionAttributeNames=names,
                                   ExpressionAttributeValues={**vals, ":q": "queued", ":l": _dec(now + delay_s), ":m": -1})
            return True
        except ClientError as e:
            if _cond_failed(e):
                return False
            raise

    def finish(self, item: dict, worker: str, attempt: int, status: str, now: float,
               result: str | bytes | None = None, error_code: str | None = None) -> bool:
        """End this run: final status, out of the dispatch index, TTL set, and the job's queue slot
        released, in one transaction. Fenced: False when the job is no longer this run's.
        result: the JSON text, or already packed (jobs.pack_result); stored packed in result_gz."""
        cond, names, vals = self._fenced(worker, attempt)
        expr = "SET #s = :st, finished = :t, #ttl = :ttl"
        names = {**names, "#ttl": "ttl"}
        vals = {**vals, ":st": status, ":t": _dec(now), ":ttl": int(now + jobs.JOB_TTL_S)}
        if result is not None:
            expr += ", #res = :res"
            names["#res"] = "result_gz"
            vals[":res"] = result if isinstance(result, bytes) else jobs.pack_result(result)
        if error_code is not None:
            expr += ", error_code = :e"
            vals[":e"] = error_code
        tx = [{"Update": {"TableName": self.table_name, "Key": {"id": item["id"]},
                          "UpdateExpression": expr + " REMOVE dispatch", "ConditionExpression": cond,
                          "ExpressionAttributeNames": names, "ExpressionAttributeValues": vals}},
              {"Update": {"TableName": self.table_name, "Key": {"id": item.get("queue") or jobs.QUEUE_SHARED[0]},
                          "UpdateExpression": "ADD n :m", "ExpressionAttributeValues": {":m": -1}}}]
        # A conflict cancels the whole transaction (nothing written), so a retry cannot release the
        # queue slot twice. A try whose answer was lost (botocore retries a timeout or a 5xx) can
        # have written: the retry then fails the fence, and _finished_by() tells the two cases apart.
        for i in range(FINISH_CONFLICT_TRIES):
            try:
                self.ddb.transact_write_items(TransactItems=tx)
                return True
            except ClientError as e:
                codes = _tx_codes(e)
                if codes and codes[0] == "ConditionalCheckFailed":
                    return self._finished_by(item["id"], worker, attempt, status)
                if "TransactionConflict" not in codes:
                    raise
                _log_conflict("finish", i, FINISH_CONFLICT_TRIES)
                if i + 1 >= FINISH_CONFLICT_TRIES:
                    raise
                time.sleep(random.uniform(*CONFLICT_JITTER_S))
        raise Conflict()  # not reached

    def _finished_by(self, jid: str, worker: str, attempt: int, status: str) -> bool:
        """After a failed fence: True when this run itself already wrote the end (an earlier try
        whose answer was lost), False when the job is another run's (the lease was lost)."""
        cur = self.get_job(jid) or {}
        return (cur.get("status") == status and cur.get("worker") == worker
                and int(cur.get("attempts", -1)) == attempt and "dispatch" not in cur)

    def heartbeat(self, name: str, info: dict, now: float) -> None:
        self.table.update_item(Key={"id": "workers"}, UpdateExpression="SET w = if_not_exists(w, :empty)",
                               ExpressionAttributeValues={":empty": {}})
        self.table.update_item(Key={"id": "workers"}, UpdateExpression="SET w.#n = :i",
                               ExpressionAttributeNames={"#n": name},
                               ExpressionAttributeValues={":i": _dec({**info, "seen": now})})

    def indexed(self, klass: str) -> int:
        """Jobs of one dispatch class that are queued or running (index count; eventually consistent)."""
        n, kw = 0, {}
        while True:
            r = self.table.query(IndexName=DISPATCH_INDEX, Select="COUNT",
                                 KeyConditionExpression=Key("dispatch").eq(klass), **kw)
            n += int(r.get("Count", 0))
            if "LastEvaluatedKey" not in r:
                return n
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def reconcile(self, seen: dict) -> dict:
        """Correct a queue counter that is higher than the jobs in the index (a lost decrement),
        when it was too high at two checks in a row with the same value. `seen` is the state of the
        last call; returns the new state. Conditional on the observed value (no race with a submit).
        A counter that is too low is left alone: it lets a few more jobs in, nothing worse."""
        state = {}
        for key, classes in ((jobs.QUEUE_SHARED[0], ("m", "a")), (jobs.QUEUE_OWNER[0], ("o",))):
            have = self.counter(key)
            want = sum(self.indexed(c) for c in classes)
            if have > want:
                if seen.get(key) == have:
                    try:
                        self.table.update_item(Key={"id": key}, UpdateExpression="SET n = :w",
                                               ConditionExpression="n = :h",
                                               ExpressionAttributeValues={":w": want, ":h": have})
                    except ClientError as e:
                        if not _cond_failed(e):
                            raise
                else:
                    state[key] = have
        return state

    def put_page(self, key: str, data: bytes) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType="image/png",
                           CacheControl="public, max-age=31536000, immutable")

    def put_log(self, key: str, record: dict) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=json.dumps(record, separators=(",", ":")).encode(),
                           ContentType="application/json")
