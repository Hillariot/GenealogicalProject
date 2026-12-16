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

    def __init__(self, config, store, transport, check):
        self.store = store
        self.profiles = {endpoint_id(p): p for p in config.endpoints}
        self.transport = transport
        self.config = config
        self.check = check

    def _claim(self, state, ticket, role, avoid):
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
        choices = []
        for host in self.profiles:
            slot = slots.setdefault(host, {})
            if slot.get("until", 0) > now:
                continue
            if any(
                host in other["hosts"] and (other["priority"], key) < (item["priority"], ticket)
                for key, other in queue.items()
            ):
                continue
            choices.append((host in avoid, slot.get("last", 0), host))
        if not choices:
            return None
        *_, host = min(choices)
        slot = slots[host]
        # A crashed worker leaves a dirty slot. Lease expiry permits a probe only.
        probe = slot.get("dirty", False)
        slot.update(
            owner=ticket,
            until=now + max(10, 4 * self.profiles[host].timeout_seconds),
            dirty=True,
            last=now,
        )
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

    def acquire(self, role, avoid):
        ticket = uuid4().hex
        obtained = False
        unavailable = set()
        try:
            while True:
                self.check()
                claim = self.store.update(
                    "pool", lambda state: self._claim(state, ticket, role, avoid)
                )
                if claim:
                    host, probe = claim
                    if not probe or self.idle(host):
                        obtained = True
                        return host, ticket
                    self.release(host, ticket, True, True)
                    unavailable.add(host)
                    if len(unavailable) == len(self.profiles):
                        raise QwenUnavailable("No confirmed idle endpoint")
                time.sleep(0.015)
        finally:
            if not obtained:
                self.store.update(
                    "pool",
                    lambda state: state["queue"].pop(ticket, None) if "queue" in state else None,
                )

    def fence(self, host, ticket):
        def renew(state):
            slot = state.get("slots", {}).get(host, {})
            if slot.get("owner") != ticket or slot["until"] <= time.time():
                raise QwenUnavailable("Lost endpoint lease")
            slot["until"] = time.time() + max(10, 4 * self.profiles[host].timeout_seconds)

        self.store.update("pool", renew)

    def release(self, host, ticket, failed=False, uncertain=False):
        def finish(state):
            slot = state.get("slots", {}).get(host, {})
            if slot.get("owner") == ticket:
                slot.update(
                    owner=None,
                    dirty=uncertain,
                    until=time.time() + self.config.cooldown_seconds if failed else 0,
                )

                return True
            return False

        return self.store.update("pool", finish)

    def status(self):
        def read(state):
            now = time.time()
            return {
                host: dict(
                    busy=int(bool(slot.get("owner")) and slot["until"] > now),
                    quarantined=int(bool(slot.get("dirty")) and not slot.get("owner")),
                    cooling=int(not slot.get("owner") and slot.get("until", 0) > now),
                )
                for host in self.profiles
                for slot in [state.get("slots", {}).get(host, {})]
            }

        return self.store.update("pool", read)
