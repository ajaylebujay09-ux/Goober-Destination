"""Where the latest ESP32 readings are kept.

- On your laptop: in memory (simple, fast).
- On Vercel: the server can restart or run several copies, so memory is not
  shared. If a free Upstash Redis database is connected to the Vercel project
  (Vercel -> Storage -> Upstash Redis), its environment variables are found
  automatically and the readings are stored there instead.
"""
from __future__ import annotations

import json
import os
import threading
import time

import requests

KEY_PREFIX = "goober:sensor:"
INDEX_KEY = "goober:sensors"


def _redis_settings() -> tuple[str, str] | None:
    for url_name, token_name in (("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"),
                                 ("KV_REST_API_URL", "KV_REST_API_TOKEN")):
        url, token = os.environ.get(url_name), os.environ.get(token_name)
        if url and token:
            return url.rstrip("/"), token
    return None


class MemoryStore:
    kind = "memory"

    def __init__(self):
        self._data: dict = {}
        self._history: dict = {}
        self._lock = threading.Lock()

    def save(self, reading: dict, keep: int) -> None:
        with self._lock:
            self._data[reading["device_id"]] = reading
            h = self._history.setdefault(reading["device_id"], [])
            h.append(reading)
            del h[:-keep]

    def latest(self) -> list[dict]:
        with self._lock:
            return list(self._data.values())

    def history(self, device_id: str) -> list[dict]:
        with self._lock:
            return list(self._history.get(device_id, []))


class RedisStore:
    """Upstash Redis over its REST API (works on serverless hosts, no extra library)."""
    kind = "redis"

    def __init__(self, url: str, token: str, session=None):
        self.url, self.token = url, token
        self.http = session or requests

    def _cmd(self, *args):
        r = self.http.post(self.url, json=list(args), headers={"Authorization": f"Bearer {self.token}"}, timeout=5)
        r.raise_for_status()
        return r.json().get("result")

    def save(self, reading: dict, keep: int) -> None:
        dev = reading["device_id"]
        text = json.dumps(reading)
        self._cmd("SET", KEY_PREFIX + dev, text)
        self._cmd("SADD", INDEX_KEY, dev)
        self._cmd("LPUSH", KEY_PREFIX + dev + ":h", text)
        self._cmd("LTRIM", KEY_PREFIX + dev + ":h", 0, keep - 1)

    def latest(self) -> list[dict]:
        devices = self._cmd("SMEMBERS", INDEX_KEY) or []
        out = []
        for dev in devices:
            text = self._cmd("GET", KEY_PREFIX + dev)
            if text:
                out.append(json.loads(text))
        return out

    def history(self, device_id: str) -> list[dict]:
        items = self._cmd("LRANGE", KEY_PREFIX + device_id + ":h", 0, -1) or []
        return [json.loads(t) for t in reversed(items)]


def make_store():
    s = _redis_settings()
    return RedisStore(*s) if s else MemoryStore()


def now() -> float:
    return time.time()
