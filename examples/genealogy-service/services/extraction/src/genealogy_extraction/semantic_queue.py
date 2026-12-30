"""Cross-process admission. Only tickets, endpoint hashes and timings enter the queue."""

import json
import os
import sqlite3
import time
from contextlib import closing
from hashlib import sha256
from threading import Lock
from uuid import uuid4

import httpx

from genealogy_extraction.qwen import QwenUnavailable

# Serialize the short local writer sections before SQLite's process-level
# arbitration. This avoids escalating SQLITE_BUSY backoff between sibling threads.
_local_writer = Lock()


class Store:
    """Short atomic read/modify/write operations. Never hold a transaction during inference."""

    def __init__(self, config):
        self.path = config.database
        self.redis = None
        if self.path:
            with _local_writer, closing(sqlite3.connect(self.path)) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS semantic_v3 (id TEXT PRIMARY KEY, expires REAL, body TEXT)"
                )
                db.execute(
                    "DELETE FROM semantic_v3 WHERE expires > 0 AND expires <= ?", (time.time(),)
                )
                db.commit()
        else:
            import redis

            self.redis = redis.Redis.from_url(
                os.environ[config.redis_env],
                socket_timeout=3,
                socket_connect_timeout=3,
                decode_responses=True,
            )

    def update(self, key, change, ttl=0):
        try:
            return self._update(key, change, ttl)
        except sqlite3.Error:
            raise QwenUnavailable("Semantic coordinator unavailable") from None
        except Exception as exc:
            if self.redis:
                from redis.exceptions import RedisError

                if isinstance(exc, RedisError):
                    raise QwenUnavailable("Semantic coordinator unavailable") from None
            raise

    def _update(self, key, change, ttl=0):
        name = "semantic:v3:" + key
        if self.redis:

            def transaction(pipe):
                original = pipe.get(name) or "{}"
                state = json.loads(original)
                result = change(state)
                pipe.multi()
                body = json.dumps(state)
                if ttl or original != body:
                    pipe.set(name, body, ex=ttl or None)
                else:
                    pipe.exists(name)
                return result

            return self.redis.transaction(transaction, name, value_from_callable=True)
        with _local_writer, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT body FROM semantic_v3 WHERE id=? AND (expires=0 OR expires>?)",
                (name, time.time()),
            ).fetchone()
            state = json.loads(row[0]) if row else {}
            result = change(state)
            body = json.dumps(state)
            if row and row[0] == body and not ttl:
                return result
            db.execute(
                "INSERT OR REPLACE INTO semantic_v3 VALUES (?,?,?)",
                (name, time.time() + ttl if ttl else 0, body),
            )
            return result


def endpoint_id(profile):
    return sha256(str(httpx.URL(profile.url)).rstrip("/").encode()).hexdigest()


class Admission:
    """Give older reviewers precedence after a bounded extraction head start."""

    fast_failover = False

    def __init__(self, config, store, transport, check):
        self.store = store
        self.profiles = {endpoint_id(p): p for p in config.endpoints}
        self.transport = transport
        self.config = config
        self.check = check

    def _claim(self, state, ticket, role, avoid, operation=None):
        now = time.time()
        queue = state.setdefault("queue", {})
        slots = state.setdefault("slots", {})
        for old in list(queue):
            if queue[old]["alive"] < now:
                del queue[old]
        item = queue.setdefault(
            ticket,
            dict(priority=now + (0.15 if role == "review" else 0), hosts=list(self.profiles)),
        )
        if item.get("alive", 0) < now + 4:
            item["alive"] = now + 5
        # A previous attempt (possibly a crashed worker) may still be generating.
        # Serialize the same operation across hosts until its slot is proven idle.
        pinned = next(
            (h for h, s in slots.items() if operation and s.get("operation") == operation), None
        )
        if pinned and pinned not in self.profiles:
            raise QwenUnavailable("Unconfirmed previous endpoint")
        # Don't spend the last retry on a known bad host just because the
        # healthy sibling is finishing another window.
        fresh = [
            h for h in self.profiles if h not in avoid and not slots.get(h, {}).get("dirty", False)
        ]
        busy = [h for h in self.profiles if h not in avoid and slots.get(h, {}).get("owner")]
        item["hosts"] = (
            [pinned] if pinned else ((fresh + busy if avoid else []) or list(self.profiles))
        )
        choices = []
        for host in item["hosts"]:
            slot = slots.setdefault(host, {})
            if slot.get("until", 0) > now:
                continue
            if any(
                host in other["hosts"] and (other["priority"], key) < (item["priority"], ticket)
                for key, other in queue.items()
            ):
                continue
            # After backoff a single ordinary request probes the half-open host.
            choices.append(
                (
                    host in avoid,
                    not bool(slot.get("failures")),
                    slot.get("cost", 0),
                    slot.get("last", 0),
                    host,
                )
            )
        if not choices:
            if self.fast_failover and all(
                not slots[h].get("owner") and slots[h].get("until", 0) > now + 1
                for h in item["hosts"]
            ):
                raise QwenUnavailable("Model endpoints cooling down")
            return None
        *_, host = min(choices)
        slot = slots[host]
        # A crashed worker leaves a dirty slot. Lease expiry permits a probe only.
        probe = slot.get("dirty", False)
        slot.pop("writing", None)
        slot.update(
            owner=ticket,
            until=now + max(10, 4 * self.profiles[host].timeout_seconds),
            dirty=True,
            probing=probe,
            last=now,
        )
        if operation and not probe:
            slot["operation"] = operation
        del queue[ticket]
        return host, probe

    def idle(self, host):
        profile = self.profiles[host]
        if profile.protocol != "llama_cpp":
            return False
        try:
            with httpx.Client(
                transport=self.transport, trust_env=False, timeout=min(2, profile.timeout_seconds)
            ) as client:
                response = client.get(profile.url + "/slots")
                response.raise_for_status()
                slots = response.json()
                return (
                    isinstance(slots, list)
                    and len(slots) == 1
                    and isinstance(slots[0], dict)
                    and slots[0].get("is_processing") is False
                )
        except (httpx.HTTPError, ValueError):
            return False

    def acquire(self, role, avoid, operation=None, *, check_unit=None):
        ticket = uuid4().hex
        obtained = False
        unavailable = set()
        try:
            while True:
                (check_unit or self.check)()
                claim = self.store.update(
                    "pool", lambda state: self._claim(state, ticket, role, avoid, operation)
                )
                if claim:
                    host, probe = claim
                    if not probe:
                        obtained = True
                        return host, ticket
                    if self.idle(host):
                        # Re-enter arbitration after clearing the old operation.
                        # Another eligible endpoint can now take a retry.
                        self.release(host, ticket)
                        continue
                    self.release(host, ticket, True, True)
                    unavailable.add(host)
                    if len(unavailable) == len(self.profiles) or (
                        operation
                        and self.store.update(
                            "pool",
                            lambda state, host=host: (
                                state["slots"][host].get("operation") == operation
                            ),
                        )
                    ):
                        raise QwenUnavailable("No confirmed idle endpoint")
                time.sleep(0.015)
        finally:
            if not obtained:
                self.store.update(
                    "pool",
                    lambda state: state["queue"].pop(ticket, None) if "queue" in state else None,
                )

    def fence(self, host, ticket, *, writing=None):
        def renew(state):
            slot = state.get("slots", {}).get(host, {})
            if slot.get("owner") != ticket or slot["until"] <= time.time():
                raise QwenUnavailable("Lost endpoint lease")
            if writing is not None:
                slot["writing"] = writing
            slot["until"] = time.time() + max(10, 4 * self.profiles[host].timeout_seconds)

        self.store.update("pool", renew)

    def received(self, host, ticket):
        # An answer from the endpoint proves the request reached it.
        # Finishing the local write alone does not establish that fact.
        def finish(state):
            slot = state.get("slots", {}).get(host, {})
            if slot.get("owner") == ticket and slot.get("until", 0) > time.time():
                slot["writing"] = False
                return True
            return False

        if hasattr(self.store, "release_ticket"):
            return self.store.release_ticket(host, ticket, finish)
        return self.store.update("pool", finish)

    def release(self, host, ticket, failed=False, uncertain=False, *, verified=True):
        def finish(state):
            slot = state.get("slots", {}).get(host, {})
            if slot.get("owner") == ticket and slot["until"] > time.time():
                if not uncertain:
                    slot.pop("operation", None)
                delay = 0
                if failed:
                    failures = slot.get("failures", 0) + 1
                    slot["failures"] = failures
                    delay = max(
                        self.config.cooldown_seconds,
                        min(
                            self.config.max_backoff_seconds,
                            self.config.cooldown_seconds * 2 ** min(16, failures - 1),
                        ),
                    )
                    slot["opens"] = slot.get("opens", 0) + 1
                elif verified and not slot.get("probing"):
                    if slot.get("failures"):
                        slot["recoveries"] = slot.get("recoveries", 0) + 1
                    slot["failures"] = 0
                    sample = max(0, time.time() - slot["last"])
                    slot["cost"] = 0.75 * slot.get("cost", sample) + 0.25 * sample
                slot.update(
                    owner=None,
                    writing=False,
                    probing=False,
                    dirty=uncertain,
                    until=time.time() + delay if delay else 0,
                )

                return True
            return False

        # A late HTTP completion can relinquish only its own ticket. It
        # cannot renew it, acquire a slot, or publish a stale job result.
        if hasattr(self.store, "release_ticket"):
            return self.store.release_ticket(host, ticket, finish)
        return self.store.update("pool", finish)

    def status(self):
        def read(state):
            now = time.time()
            return {
                host: dict(
                    failures=slot.get("failures", 0),
                    opens=slot.get("opens", 0),
                    recoveries=slot.get("recoveries", 0),
                    half_open=int(
                        bool(slot.get("failures"))
                        and (bool(slot.get("owner")) or slot.get("until", 0) <= now)
                    ),
                    busy=int(bool(slot.get("owner")) and slot["until"] > now),
                    quarantined=int(
                        bool(slot.get("dirty"))
                        and (not slot.get("owner") or slot.get("until", 0) <= now)
                    ),
                    cooling=int(not slot.get("owner") and slot.get("until", 0) > now),
                )
                for host in self.profiles
                for slot in [state.get("slots", {}).get(host, {})]
            }

        return self.store.update("pool", read)
