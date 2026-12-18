"""State backend for rate limits, budgets and the response cache.

Two implementations behind one small interface:
  MemoryBackend - default, a dict and a lock. Fine for one gateway process.
  RedisBackend  - used when REDIS_URL is set. Needed once you run more than
                  one gateway replica, because every replica must see the same
                  spend and the same token buckets.
"""
from __future__ import annotations

import threading
import time
from typing import Protocol


class Backend(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ttl: int | None = None) -> None: ...
    def incr_float(self, key: str, amount: float) -> float: ...
    def take_token(self, key: str, capacity: float, refill_per_sec: float, cost: float = 1.0) -> tuple[bool, float]: ...


class MemoryBackend:
    def __init__(self, clock=time.monotonic):
        self._data: dict[str, tuple[str, float | None]] = {}
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def get(self, key):
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            value, exp = item
            if exp is not None and exp < self._clock():
                del self._data[key]
                return None
            return value

    def set(self, key, value, ttl=None):
        with self._lock:
            self._data[key] = (value, self._clock() + ttl if ttl else None)

    def incr_float(self, key, amount):
        with self._lock:
            cur = float(self._data.get(key, ("0", None))[0])
            cur += amount
            self._data[key] = (repr(cur), None)
            return cur

    def take_token(self, key, capacity, refill_per_sec, cost=1.0):
        """Classic token bucket. Returns (allowed, seconds_until_next_token)."""
        with self._lock:
            now = self._clock()
            tokens, last = self._buckets.get(key, (capacity, now))
            tokens = min(capacity, tokens + (now - last) * refill_per_sec)
            if tokens >= cost:
                self._buckets[key] = (tokens - cost, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            wait = (cost - tokens) / refill_per_sec if refill_per_sec > 0 else float("inf")
            return False, wait


# The bucket update has to be atomic across replicas, so it runs as a Lua
# script inside Redis. Time comes from the caller so tests can control it.
_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil then tokens = capacity; ts = now end
tokens = math.min(capacity, tokens + (now - ts) * rate)
local allowed = 0
if tokens >= cost then tokens = tokens - cost; allowed = 1 end
redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', key, 3600)
return {allowed, tostring(tokens)}
"""


class RedisBackend:
    def __init__(self, client, clock=time.time):
        self.r = client
        self._clock = clock
        self._bucket = self.r.register_script(_BUCKET_LUA)

    @classmethod
    def from_url(cls, url: str):
        import redis
        return cls(redis.Redis.from_url(url, decode_responses=True))

    def get(self, key):
        return self.r.get(key)

    def set(self, key, value, ttl=None):
        self.r.set(key, value, ex=ttl)

    def incr_float(self, key, amount):
        return float(self.r.incrbyfloat(key, amount))

    def take_token(self, key, capacity, refill_per_sec, cost=1.0):
        allowed, tokens = self._bucket(keys=[key], args=[capacity, refill_per_sec, self._clock(), cost])
        if int(allowed):
            return True, 0.0
        tokens = float(tokens)
        return False, (cost - tokens) / refill_per_sec if refill_per_sec > 0 else float("inf")


def make_backend(redis_url: str | None) -> Backend:
    if redis_url:
        return RedisBackend.from_url(redis_url)
    return MemoryBackend()
