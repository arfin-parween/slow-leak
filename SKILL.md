---
name: slow-leak
description: Find memory that grows with every request and never comes back, the leak that passes every test and kills the worker after a day in production. Use when writing or reviewing long-running code (web servers, APIs, workers, queue consumers, websocket servers, daemons, bots) that caches results, keeps history, registers callbacks/listeners/subscribers, or holds module-level dicts, lists or sets; and whenever someone reports "memory keeps growing", "the pod gets OOMKilled", "we restart it every night", "it gets slower over time", or a memory graph that only goes up. Runs the server under thousands of requests, reads its memory after each round, and for Python names the exact containers that keep growing and the lines that filled them. Also use before adding a cache, memoization or an in-memory store.
---

# slow-leak

A leak doesn't fail a test. Tests run 50 requests in a fresh process; the leak adds 3 KB per request and the worker dies at request 170,000, tomorrow afternoon. The usual "fix" is to guess at the cache and restart nightly. Measure instead: send thousands of requests, watch memory round by round, and find out what is holding on.

The script is `scripts/leakcheck.py` (Python 3.8+, standard library only). Run it from the project folder.

## Workflow

### 1. Know what "flat" looks like

Memory rising during the first few hundred requests is normal: imports, pools, caches warming. A leak is memory that **keeps** rising, round after round, in proportion to traffic. A cache with a limit rises and then levels off. Only a run with many rounds tells them apart, so never decide from two readings or from a short test.

### 2. Run the server under realistic traffic

Pick requests that look like production, with the variety that matters: different users, ids, query strings. A leak keyed on user id never shows if every request uses `user=1`.

```bash
python scripts/leakcheck.py --serve "python app.py --port {port}" \
  --request "GET /report?user=u{i}&days=30" \
  --request 'POST /events {"user": "u{i}", "type": "view"}' \
  --request 'POST /cart {"cart": "c{i%200}", "items": ["SKU-1"]}' \
  -n 6000 --trace
```

- `{i}` is the request number (a new user every time), `{i%200}` cycles through 200 values (the same 200 carts updated again and again, which is how real carts behave). Choose these deliberately: something that is bounded in production should cycle; something that is unbounded (users, sessions, request ids) should grow.
- `--serve` starts the server on a free port and stops it after. For a server that's already running, use `--base http://127.0.0.1:8000 --pid <pid>`. Any language works for the memory readings, since they come from the OS (RSS of the process and its children).
- `--trace` (Python only) runs tracemalloc inside the server and reports two things. First, **containers still growing**: dicts, lists, sets, deques and lru_caches by name (`app._report_cache`, `app.bus._subscribers`), with their size at the start, halfway and end, plus the last items in them. Second, **lines that allocated memory still alive at the end**, with the call chain. Containers that grew and then stopped are listed apart, as bounded and probably fine.
- `--py module:func --args '{"user": "u{i}"}'` calls a function in-process instead (a job handler, a message consumer, a library call), measured with tracemalloc.

Exit code 1 means it's leaking. Read the per-request number and the extrapolation: "+3 KB per request, a 512 MB worker fills up after ~170,000 requests" is what to tell the user.

### 3. Fix what holds the memory, not where it was allocated

The line that allocated is often not the line that keeps. A `json.dumps` line allocates; the dict it's stored in keeps it. Use the container list first, then the lines to understand what's inside. The usual causes, and fixes, are in [references/leaks.md](references/leaks.md):

| holds memory | fix |
|---|---|
| a cache dict keyed by user/query/id, never evicted | a size limit (LRU) and/or a TTL; `lru_cache(maxsize=N)`, never `maxsize=None` on unbounded keys |
| a list/history appended per request "for debugging" | `deque(maxlen=N)`, or write it to the log/DB |
| a callback/listener/subscriber registered per request | register once, or keep one entry per key (replace, don't append), and unsubscribe when done |
| a closure that captured the request, handler, socket or big object | capture only the values needed |
| per-connection state never removed on disconnect | remove it in `finally` / on close |
| `@lru_cache` on a method (holds `self` forever) | cache on a module function with hashable args, or per instance |

**Don't** call these fixes: `gc.collect()` (a leak is reachable memory, so the collector can't free it), restarting workers every N requests (hides it and makes it everyone's problem), or a bigger instance. And don't stop at the first container you recognize. Fix everything in "still growing", then measure again.

While fixing, check behavior: leaked callbacks are often still *called*, so stale subscribers can produce wrong results (an old cart's items overwriting the new total). Run the tests, and add one for the behavior the leak broke.

### 4. Measure again, longer

Re-run the same command. The fixed run should say FLAT or LEVELS OFF **with no container still growing**. After fixing the big leaks, a small one can hide in the noise. A few hundred bytes per request doesn't show in 6,000 requests, and the allocator reuses the memory the other fixes freed. If the trace says a container is still growing, it's not fixed, even when memory looks flat. The script flags it. Then run it longer without `--trace` (`-n 60000`) for the honest per-request number.

### 5. Report

Give the before/after:

```
                      before            after
memory per request    +3.0 KB           flat
60,000 requests       +175 MB           +2 MB
still growing         _report_cache,    none
                      RECENT_EVENTS,
                      bus._subscribers
tests                 4/4, new one fails  5/5
```

Name each container that was growing, what bounds it now, and the behavior change if any (cache size, how many events the debug page keeps).

## Writing new code

When you add a cache, a history, an in-memory store or a subscription, decide in the same edit what removes entries: a size limit, a TTL, an unsubscribe, a `finally`. Then run leakcheck with `{i}` traffic before calling it done. "Unbounded" is fine only for things that are bounded by nature (200 products, 50 config keys), and then say why in a comment.

## Scope

- Memory numbers are the process tree's resident memory (Windows, Linux, macOS), so any server language works. Names and lines (`--trace`, `--py`) are Python only. For Node use `--inspect` heap snapshots; for the JVM a heap dump. The workflow is the same.
- `--trace` makes the server slower and adds tracemalloc's own memory to the readings. Use it to find the cause, and a run without it for the numbers.
- A container is named when it's reachable from a module (global, attribute of a global, lru_cache). Memory held only by a running thread or a closure shows up in the lines list, not the container list.
- Native leaks (C extensions, unclosed native handles) show in the memory readings but not in tracemalloc.
