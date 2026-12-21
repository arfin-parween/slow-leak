# slow-leak

**Day 16 of [30 Days of Claude Skills](https://github.com/arfin-parween/30-days-of-claude-skills)**

![Before and after: a storefront API grew 175 MB over 60,000 requests, about 3 KB per request, so a 512 MB worker dies after roughly 170,000 requests; after the fix memory stays flat at +2 MB over the same 60,000 requests](assets/before-after.png)

A memory leak never fails a test. Tests run 50 requests in a fresh process. The leak adds 3 KB per request, and the worker gets OOMKilled tomorrow afternoon, at request 170,000. Then someone adds a nightly restart.

The usual causes are code an assistant writes every day: a cache dict with no limit, a list of "recent events for the debug page", a callback subscribed on every request. `slow-leak` makes Claude **run the server under thousands of requests and read its memory round by round**. For Python it **names the containers that keep growing** and the lines that filled them. Then it fixes what holds the memory and measures again, longer.

## The demo

A storefront API ([`before/app.py`](examples/api/before/app.py)): a seller sales report (cached), analytics events (kept for a debug page), and carts whose totals update live when a price changes. Four tests, all green.

```
$ python ../../../scripts/leakcheck.py --serve "python app.py --port {port}" \
    --request "GET /report?user=u{i}&days=30" \
    --request 'POST /events {"user": "u{i}", "type": "view", "sku": "SKU-0042"}' \
    --request 'POST /cart {"cart": "c{i%200}", "items": ["SKU-0001", "SKU-0042", "SKU-0107"]}' \
    -n 60000

Warm-up: 300 requests. Memory 12.7 MB.

  requests     memory     change
         0    12.7 MB
     5,000    27.7 MB   +15.0 MB
    10,000    42.6 MB   +29.9 MB
    20,000    71.7 MB   +59.0 MB
    30,000   100.5 MB   +87.8 MB
    40,000   130.1 MB  +117.4 MB
    50,000   159.0 MB  +146.3 MB
    60,000   187.7 MB  +175.0 MB

LEAKING: about +3.0 KB per request, still growing at the end, no plateau.
  At 1,000,000 requests: about +2.8 GB. A worker with 512 MB fills up after about 111,630 more requests.
Responses: all 60,000 OK (507 requests/s).
```

`--trace` says what's holding it:

```
What grew inside the program (tracemalloc + gc):
  containers still growing (start -> halfway -> end)
    app.RECENT_EVENTS     list   100 -> 1,100 -> 2,100 items
    app.bus._subscribers  list   100 -> 1,100 -> 2,100 items
                          last: function price_cart.<locals>.on_price_change; ...
    app._report_cache     dict   100 -> 1,100 -> 2,100 entries
  grew, then stopped (bounded, probably fine)
    app.CART_TOTALS       dict   100 -> 200 -> 200 entries
  lines that allocated memory still alive at the end
      +8.4 MB  app.py:34  sales_report()  _report_cache[key] = json.dumps({"user": user, ...  <- app.py:90
      +1.2 MB  app.py:97  do_POST()  body = json.loads(self.rfile.read(...
    +516.9 KB  app.py:43  track()  RECENT_EVENTS.append(dict(event, at=time.time()))  <- app.py:99
    +406.2 KB  app.py:68  price_cart()  def on_price_change(sku, price):  <- app.py:101
```

Three leaks. `CART_TOTALS` grew too, but stopped at the 200 carts in the traffic, so it's listed apart. The third leak is the nasty one: every `/cart` request subscribes a new callback, and that callback captured the request handler, its parsed body included.

### The first fix guesses

Bound the cache (LRU, 256 reports) and the event list (`deque(maxlen=500)`): the two leaks anyone would spot in review. [`first-fix/`](examples/api/first-fix/app.py), measured the same way:

| 60,000 requests | memory | per request | 512 MB worker dies after |
|---|---|---|---|
| before | **+175 MB** | 3.0 KB | ~170,000 requests |
| first fix (cache + events bounded) | **+69 MB** | 1.1 KB | ~450,000 requests |
| after (all three fixed) | **+2.2 MB**, flat from 10,000 on | 0 | never |

The first fix still leaks a gigabyte per million requests. The trace shows the reason in one line: `app.bus._subscribers  list  100 -> 1,100 -> 2,100 items`.

### The leak was also a bug

The leaked callbacks don't just sit there: they still run. When a cart changes its items, the old subscriptions keep reacting to price changes of items that are no longer in the cart, and overwrite its total. None of the four tests updated the same cart twice. The test added with the fix does, and fails on `before/` and `first-fix/`:

```
$ python test_app.py before      FAILED (failures=1)   test_updated_cart_uses_new_items
$ python test_app.py first-fix   FAILED (failures=1)
$ python test_app.py after       OK  (5 tests)
```

[`after/`](examples/api/after/app.py) subscribes **once** for all carts and keeps one entry per cart (replaced, not appended, at most 10,000). Behavior is otherwise the same: the same report JSON, the debug page shows the last 50 events.

Run it yourself (Python 3.8+, nothing to install; on Windows use `python`):

```bash
git clone https://github.com/arfin-parween/slow-leak
cd slow-leak/examples/api/before        # or first-fix, or after
python3 ../../../scripts/leakcheck.py --serve "python3 app.py --port {port}" \
  --request "GET /report?user=u{i}&days=30" \
  --request 'POST /events {"user": "u{i}", "type": "view", "sku": "SKU-0042"}' \
  --request 'POST /cart {"cart": "c{i%200}", "items": ["SKU-0001", "SKU-0042", "SKU-0107"]}' \
  -n 6000 --trace
```

Your megabytes will differ. A line that only goes up won't.

## How it works

[`scripts/leakcheck.py`](scripts/leakcheck.py) starts your server (`--serve`, on a free port) or attaches to a running one (`--base` + `--pid`). It warms it up, then sends N requests in rounds and reads the memory of the server process and its children after each round: resident memory on Linux and macOS, private bytes on Windows (Windows trims the working set, which makes RSS jump around). `{i}` in a request is the request number, a new user every time. `{i%200}` cycles through 200 values, for things that are bounded in real life.

It classifies the curve:

- **LEAKING**: still rising at the end. It gives the bytes per request and when a worker of a given size (`--limit`, default 512 MB) fills up.
- **LEVELS OFF**: rose, then stopped. A cache filling to its limit, or warm-up.
- **FLAT**.

`--trace` (Python) puts a `sitecustomize` on the server's path that starts tracemalloc. At the start, halfway and the end it records the size of every dict, list, set, deque and `lru_cache`, found through `gc` and by walking module globals (CPython stops tracking dicts that hold only strings, so `gc` alone misses caches). It names them (`app.bus._subscribers`) and lists the project lines that allocated the memory still alive at the end, with their callers. Some leaks are small enough to hide in the noise for a while. If memory looks flat but a container is still growing, it says so and exits 1. `--py module:func` does the same for a function called in-process: a job handler, a consumer, a library call.

Claude uses it to measure before touching anything, and fixes what *holds* the memory, not just the line that allocated it. The patterns are in [the reference](references/leaks.md). It checks the behavior the leak may have broken, and measures again until nothing is still growing.

It triggers when you write or review long-running code (servers, workers, consumers, bots) with caches, histories, listeners or module-level state. It also triggers on *"memory keeps growing"*, *"the pod gets OOMKilled"* or *"we restart it every night"*.

## Install

**Claude Code** (all projects):

```bash
git clone https://github.com/arfin-parween/slow-leak ~/.claude/skills/slow-leak
```

For one project only, clone it into `.claude/skills/slow-leak` inside that project. To update: `git -C ~/.claude/skills/slow-leak pull`

**Claude.ai**: download the repo as a ZIP (Code → Download ZIP) and upload it under Settings → Capabilities → Skills.

## Requirements and limits

- Python 3.8+, standard library only. Works on Windows, Linux and macOS.
- Memory readings work for a server in any language. Container names and lines (`--trace`, `--py`) are Python only. For Node, use `--inspect` heap snapshots with the same workflow.
- `--trace` slows the server and adds tracemalloc's own memory to the readings. Use it to find the cause, and a run without it for the numbers.
- Memory held only by a thread or a closure (not reachable from a module) shows in the lines, not in the container list. Native leaks in C extensions show in memory but not in tracemalloc.
- Plain HTTP against a local or staging server. Don't point it at production.

## Contributing

Contributions are welcome, including your first one. [CONTRIBUTING.md](CONTRIBUTING.md) shows how to set up and check a change.

## License

MIT
