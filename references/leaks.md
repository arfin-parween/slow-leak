# Leak patterns and fixes

Every leak here is memory that is still **reachable**: something long-lived (a module global, a class attribute, a singleton, a running thread) holds a reference. The garbage collector can't free it, and `gc.collect()` does nothing. Find the holder, then bound it or let go.

## Caches without a limit

```python
_cache = {}
def report(user, days):
    key = (user, days)
    if key not in _cache:
        _cache[key] = build(user, days)      # one entry per user, forever
    return _cache[key]
```

The fix is a limit, a TTL, or both:

```python
from functools import lru_cache

@lru_cache(maxsize=256)                      # never maxsize=None on user input
def report(user, days):
    return build(user, days)
```

Or by hand, when values must expire:

```python
import collections, time
_cache = collections.OrderedDict()
def report(user, days, ttl=300, size=256):
    key, now = (user, days), time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        _cache.move_to_end(key)
        return hit[1]
    value = build(user, days)
    _cache[key] = (now, value)
    _cache.move_to_end(key)
    while len(_cache) > size:
        _cache.popitem(last=False)
    return value
```

Libraries: `cachetools.TTLCache(maxsize, ttl)`, Django's cache framework (with a backend that evicts), Redis with `EX`. In Node: `lru-cache` with `max` and `ttl`, never a plain `Map` keyed by user input.

**`@lru_cache` on a method** keeps every `self` it was called with alive (the cache is on the class function, and `self` is part of the key). Use a module-level function with plain arguments, `functools.cached_property` for per-instance values, or a cache stored on the instance.

## Histories and logs in memory

```python
RECENT = []
def track(event):
    RECENT.append(event)                      # "for the debug page"
```

Use `collections.deque(maxlen=500)`. If the history matters, it belongs in a log or a table, not in the process.

## Listeners, callbacks, subscribers

```python
def price_cart(cart_id, items, handler):
    def on_change(sku, price):
        ...
        handler.push(total)                   # closure keeps handler, its socket buffers, the request
    bus.subscribe(on_change)                  # one more subscriber per request, never removed
```

This leaks twice. The list grows, and every closure keeps everything it captured. The stale callbacks still run, so they also cost CPU on every event and can write stale results.

Fixes, best first:

- Subscribe **once** at startup, and look up the current state when the event comes in (one subscriber for all carts).
- Keep **one entry per key** (`watchers[cart_id] = items`, replace rather than append), with a limit, and remove it when the cart is checked out or the connection closes.
- Return an unsubscribe function and call it in `finally` / on disconnect.
- `weakref.WeakMethod` / `WeakSet` only when the subscriber's owner really has its own lifetime. A closure held only weakly disappears at once, and the feature silently stops working.

Same pattern elsewhere: Node `emitter.on(...)` per request ("MaxListenersExceededWarning" is this leak), DOM `addEventListener` in a component without removal, `setInterval` without `clearInterval`, signal handlers (Django `post_save.connect` inside a view), `atexit.register` in a loop, adding logging handlers per request (`logger.addHandler` in a function: also duplicates every log line).

## Per-connection / per-session state

```python
SESSIONS = {}
async def ws_handler(ws):
    SESSIONS[ws.id] = State()
    async for msg in ws:
        ...
    # missing: del SESSIONS[ws.id]  (and it must run when the client disconnects abruptly)
```

Use `try/finally: SESSIONS.pop(ws.id, None)`. Also: rate-limit buckets keyed by IP without expiry, "seen ids" sets for deduplication without a window (use a TTL or a bounded set), in-memory job status maps.

## Things that only look like leaks

- **Warm-up**: imports, connection pools, JIT, first-use caches. Rises in the first hundreds of requests, then flat.
- **A bounded cache filling up**: rises until the limit, then flat. Make sure the limit times the value size is acceptable (256 reports × 5 KB is fine; 100,000 images is not).
- **The allocator keeping freed memory**: after a spike, RSS often stays high because Python/glibc keep the pages for reuse. It stops rising, though. A leak never stops.
- **Fragmentation** in long-running processes with mixed sizes can raise RSS slowly without growing live objects. tracemalloc's total stays flat while RSS creeps. Rare, and the fix is different (fewer giant temporary objects, `MALLOC_ARENA_MAX=2` on glibc, jemalloc).

## Not fixes

| "fix" | why not |
|---|---|
| `gc.collect()` after each request | the memory is reachable; the collector frees nothing and costs time |
| restart every N requests (`max_requests`, nightly cron) | a safety net, not a fix: hides the bug, makes deploys and spikes riskier, still OOMs under a traffic burst |
| a bigger instance / higher memory limit | moves the crash to later |
| `del` on a local variable | locals already die at the end of the function; the holder is something global |
| bounding the one cache you noticed | measure again: the remaining leak can hide behind the memory the first fix freed |
