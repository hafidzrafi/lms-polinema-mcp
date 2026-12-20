"""Unit tests for thread-safe monotonic TTLCache."""

import threading

from lms_polinema_mcp.cache import TTLCache


def test_cache_set_get_invalidate_clear(monkeypatch):
    now = 100.0
    monkeypatch.setattr("lms_polinema_mcp.cache.time.monotonic", lambda: now)

    cache: TTLCache[object] = TTLCache(ttl_seconds=10.0)
    assert cache.get("k1") is None

    cache.set("k1", "v1")
    cache.set("k2", [])
    assert cache.get("k1") == "v1"
    # Falsy values remain cached rather than treated as misses.
    assert cache.get("k2") == []

    cache.invalidate("missing")
    cache.invalidate("k1")
    assert cache.get("k1") is None
    assert cache.get("k2") == []

    cache.clear()
    assert cache.get("k2") is None


def test_cache_expires_and_resets_ttl_on_overwrite(monkeypatch):
    now = 50.0
    monkeypatch.setattr("lms_polinema_mcp.cache.time.monotonic", lambda: now)

    cache: TTLCache[int] = TTLCache(ttl_seconds=30.0)
    cache.set("item", 42)
    cache.set("other", 99)

    now = 70.0
    cache.set("item", 43)

    now = 80.0
    assert cache.get("other") is None
    assert cache.get("item") == 43

    now = 100.0
    assert cache.get("item") is None


def test_cache_thread_safety():
    cache: TTLCache[int] = TTLCache(ttl_seconds=60.0)
    errors: list[Exception] = []

    def worker(offset: int) -> None:
        try:
            for i in range(100):
                key = f"k{i % 5}"
                cache.set(key, offset + i)
                _ = cache.get(key)
                if i % 20 == 0:
                    cache.invalidate(key)
        except Exception as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t * 100,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
