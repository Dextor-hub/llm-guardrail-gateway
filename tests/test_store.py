import fakeredis

from gateway.store import MemoryBackend, RedisBackend


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _bucket_behaviour(backend, clock):
    # capacity 3, refill 1 token per second
    assert [backend.take_token("k", 3, 1.0)[0] for _ in range(4)] == [True, True, True, False]
    ok, wait = backend.take_token("k", 3, 1.0)
    assert not ok and 0 < wait <= 1.0
    clock.t += 1.0
    assert backend.take_token("k", 3, 1.0)[0]
    assert not backend.take_token("k", 3, 1.0)[0]
    clock.t += 100  # refill never goes above capacity
    assert [backend.take_token("k", 3, 1.0)[0] for _ in range(4)] == [True, True, True, False]


def test_memory_token_bucket():
    c = Clock()
    _bucket_behaviour(MemoryBackend(clock=c), c)


def test_redis_token_bucket_via_fakeredis():
    c = Clock()
    r = fakeredis.FakeRedis(decode_responses=True)
    _bucket_behaviour(RedisBackend(r, clock=c), c)


def test_spend_counter_and_ttl():
    c = Clock()
    for b in (MemoryBackend(clock=c), RedisBackend(fakeredis.FakeRedis(decode_responses=True), clock=c)):
        assert b.incr_float("spend", 0.25) == 0.25
        assert abs(b.incr_float("spend", 0.5) - 0.75) < 1e-9
        b.set("x", "1", ttl=10)
        assert b.get("x") == "1"
    m = MemoryBackend(clock=c)
    m.set("y", "1", ttl=5)
    c.t += 6
    assert m.get("y") is None
