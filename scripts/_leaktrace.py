"""Memory tracing helper for leakcheck.py.

Used two ways:
  * copied as sitecustomize.py into a temp folder put on PYTHONPATH, so a Python server started by
    leakcheck.py --trace traces itself and answers "base" / "end" requests through files;
  * imported directly by leakcheck.py --py, which calls start(), mark_base() and report() itself.

report() returns two lists:
  containers: dicts, lists, sets and deques that grew between base and end, with a name such as
              "app._report_cache" or "app.bus._subscribers" when one can be found;
  lines:      the source lines (in the project) that allocated the memory still alive at the end.
"""
import gc
import json
import linecache
import os
import sys
import threading
import time
import tracemalloc
from collections import deque

FRAMES = 25
_state = {}
_SKIP_PARTS = ("site-packages", "dist-packages", "<frozen", "<string>")


def start(root=None):
    if not tracemalloc.is_tracing():
        tracemalloc.start(FRAMES)
    _state["root"] = os.path.normcase(os.path.abspath(root or os.getcwd()))


def _container_types():
    return (dict, list, set, deque)


def _reachable():
    """Containers reachable from module globals (2 attribute levels deep). gc.get_objects() misses dicts
    that hold only strings and numbers (CPython stops tracking them), so walk from the modules too."""
    seen = {}
    for mname, mod in list(sys.modules.items()):
        d = getattr(mod, "__dict__", None)
        if not isinstance(d, dict) or mname.startswith(("_leaktrace", "sitecustomize", "tracemalloc")):
            continue
        todo = [(v, 0) for k, v in list(d.items()) if not k.startswith("__")]
        while todo:
            v, depth = todo.pop()
            if id(v) in seen or isinstance(v, (type(sys), type)):
                continue
            if isinstance(v, _container_types()):
                seen[id(v)] = v
            elif depth < 2 and hasattr(v, "__dict__") and not callable(v):
                todo.extend((x, depth + 1) for x in list(vars(v).values()))
    return seen


def _candidates():
    objs = {id(o): o for o in gc.get_objects() if isinstance(o, _container_types())}
    objs.update(_reachable())
    return objs


def _lru_sizes():
    out = {}
    for obj in gc.get_objects():
        if type(obj).__name__ == "_lru_cache_wrapper" and hasattr(obj, "cache_info"):
            try:
                out[id(obj)] = (obj, obj.cache_info().currsize)
            except Exception:
                pass
    return out


def _sizes(own_ids):
    out = {}
    for i, obj in _candidates().items():
        if i not in own_ids:
            try:
                out[i] = (type(obj), len(obj))
            except Exception:
                pass
    return out


def _snapshot():
    me = os.path.normcase(os.path.abspath(__file__))
    snap = tracemalloc.take_snapshot()
    return snap.filter_traces([
        tracemalloc.Filter(False, tracemalloc.__file__),
        tracemalloc.Filter(False, me),
        tracemalloc.Filter(False, "<frozen *"),
        tracemalloc.Filter(False, linecache.__file__),
    ])


def mark_base():
    gc.collect()
    _state["base_snap"] = _snapshot()
    _state["base_sizes"] = None  # placeholder so its id isn't counted
    own = {id(_state), id(_state.get("base_sizes"))}
    sizes = _sizes(own)
    _state["base_sizes"] = sizes
    _state["base_lru"] = {i: n for i, (o, n) in _lru_sizes().items()}
    _state["base_time"] = time.time()


def _modname(m):
    if m == "__main__":
        f = getattr(sys.modules.get("__main__"), "__file__", None)
        if f:
            return os.path.splitext(os.path.basename(f))[0]
    return m


def mark_mid():
    gc.collect()
    own = {id(_state), id(_state.get("base_sizes")), id(_state.get("mid_sizes"))}
    _state["mid_sizes"] = {i: n for i, (t, n) in _sizes(own).items()}
    _state["mid_lru"] = {i: n for i, (o, n) in _lru_sizes().items()}


def _module_names():
    names = {}
    for mname, mod in list(sys.modules.items()):
        d = getattr(mod, "__dict__", None)
        if not isinstance(d, dict) or mname.startswith(("_leaktrace", "sitecustomize")):
            continue
        for k, v in list(d.items()):
            if not k.startswith("__"):
                names.setdefault(id(v), _modname(mname) + "." + k)
    return names


def _name_of(obj, modnames, depth=0):
    """Best-effort dotted name of the object holding obj."""
    if id(obj) in modnames:
        return modnames[id(obj)]
    if depth > 2:
        return None
    for ref in gc.get_referrers(obj):
        if ref is _state or isinstance(ref, type(sys._getframe())):
            continue
        tname = type(ref).__name__
        if tname == "_lru_cache_wrapper":
            fn = getattr(ref, "__wrapped__", None)
            label = _modname(getattr(fn, "__module__", "?")) + "." + getattr(fn, "__qualname__", "?")
            return label + " (lru_cache)"
        if isinstance(ref, dict):
            # attribute dict of an instance or class?
            for owner in gc.get_referrers(ref):
                if getattr(owner, "__dict__", None) is ref:
                    attr = next((k for k, v in ref.items() if v is obj), None)
                    if attr is None:
                        continue
                    if isinstance(owner, type(sys)):
                        return _modname(owner.__name__) + "." + attr
                    base = _name_of(owner, modnames, depth + 1) if not isinstance(owner, type) else \
                        getattr(owner, "__module__", "?") + "." + owner.__qualname__
                    return (base or ("<" + type(owner).__name__ + " object>")) + "." + attr
            key = next((k for k, v in ref.items() if v is obj), None)
            if key is not None:
                base = _name_of(ref, modnames, depth + 1)
                if base:
                    return "%s[%r]" % (base, key)
        if hasattr(ref, "__dict__") and not isinstance(ref, type(sys)):
            for k, v in vars(ref).items():
                if v is obj:
                    base = _name_of(ref, modnames, depth + 1)
                    return (base or ("<" + type(ref).__name__ + " object>")) + "." + k
    return None


def _sample_items(obj):
    try:
        if isinstance(obj, dict):
            items = list(obj.items())[-3:]
            return [repr(k)[:40] + ": " + type(v).__name__ for k, v in items]
        items = list(obj)[-3:]
        out = []
        for v in items:
            if callable(v) and hasattr(v, "__qualname__"):
                out.append("function " + v.__qualname__)
            else:
                out.append(type(v).__name__ + " " + repr(v)[:40])
        return out
    except Exception:
        return []


def _in_project(filename):
    f = os.path.normcase(os.path.abspath(filename))
    return f.startswith(_state["root"]) and not any(p in f for p in _SKIP_PARTS)


def report(min_growth=50, top=8):
    gc.collect()
    end_snap = _snapshot()
    base_sizes = _state.get("base_sizes") or {}
    mid_sizes = _state.get("mid_sizes") or {}
    own = {id(_state), id(base_sizes), id(mid_sizes)}
    grown = []
    snap_ids = {id(_state.get("base_snap")), id(end_snap)}
    for obj in _candidates().values():
        if id(obj) in own or id(obj) in snap_ids:
            continue
        try:
            n = len(obj)
        except Exception:
            continue
        before = base_sizes.get(id(obj))
        b = before[1] if before and before[0] is type(obj) else 0
        if n - b >= min_growth:
            grown.append((n - b, b, n, obj, mid_sizes.get(id(obj))))
    grown.sort(key=lambda t: -t[0])
    # drop containers that are just the contents of a bigger grown container (e.g. dict values)
    modnames = _module_names()
    containers = []
    for d, b, n, obj, m in grown[:40]:
        name = _name_of(obj, modnames)
        if name is None or "Snapshot object" in name or name.startswith("tracemalloc."):
            continue
        containers.append({"name": name, "type": type(obj).__name__, "before": b, "after": n, "mid": m,
                           "items": _sample_items(obj)})
        if len(containers) >= top:
            break
    base_lru = _state.get("base_lru") or {}
    for i, (fn, n) in _lru_sizes().items():
        b = base_lru.get(i, 0)
        w = getattr(fn, "__wrapped__", fn)
        lname = _modname(getattr(w, "__module__", "?")) + "." + getattr(w, "__qualname__", "?") + " (lru_cache)"
        if n - b >= min_growth and lname not in {c["name"] for c in containers}:
            containers.append({"name": lname, "type": "cache", "before": b, "after": n,
                               "mid": (_state.get("mid_lru") or {}).get(i), "items": []})
    containers.sort(key=lambda c: -(c["after"] - c["before"]))
    # lines that allocated the memory still alive
    stats = end_snap.compare_to(_state["base_snap"], "traceback")
    agg = {}
    for st in stats:
        if st.size_diff <= 0:
            continue
        frames = list(st.traceback)
        # newest frame last (3.7+); pick the newest frame inside the project
        chosen = None
        chain = []
        for fr in reversed(frames):
            if _in_project(fr.filename):
                if chosen is None:
                    chosen = fr
                elif (fr.filename, fr.lineno) != (chosen.filename, chosen.lineno):
                    chain.append(fr)
        if chosen is None:
            continue
        key = (chosen.filename, chosen.lineno)
        a = agg.setdefault(key, {"size": 0, "count": 0, "via": []})
        a["size"] += st.size_diff
        a["count"] += st.count_diff
        if not a["via"]:
            a["via"] = [(os.path.basename(f.filename), f.lineno) for f in chain[:3]]
    lines = []
    for (fn, ln), a in sorted(agg.items(), key=lambda kv: -kv[1]["size"])[:top]:
        lines.append({"file": os.path.relpath(fn, _state["root"]), "line": ln, "size": a["size"],
                      "count": a["count"], "code": linecache.getline(fn, ln).strip(),
                      "func": _func_at(fn, ln), "via": a["via"]})
    total = sum(st.size_diff for st in stats)
    return {"containers": containers, "lines": lines, "traced_growth": total}


def _func_at(fn, ln):
    """Name of the function the line is in (the nearest def above it that is less indented)."""
    line = linecache.getline(fn, ln)
    indent = len(line) - len(line.lstrip())
    for i in range(ln - 1, 0, -1):
        s = linecache.getline(fn, i)
        st = s.lstrip()
        if not st or st.startswith("#"):
            continue
        ind = len(s) - len(st)
        if ind < indent:
            if st.startswith(("def ", "async def ")):
                return st.split("def ", 1)[1].split("(")[0]
            indent = ind
            if ind == 0:
                break
    return "<module>"


def _serve_loop(ctl):
    done = set()
    while True:
        time.sleep(0.1)
        for name in ("base", "mid", "end"):
            req = os.path.join(ctl, name + ".req")
            if name in done or not os.path.exists(req):
                continue
            done.add(name)
            try:
                if name in ("base", "mid"):
                    (mark_base if name == "base" else mark_mid)()
                    out = {"ok": True}
                else:
                    out = report()
            except Exception as e:  # never take the server down
                out = {"error": repr(e)}
            tmp = os.path.join(ctl, name + ".tmp")
            with open(tmp, "w") as f:
                json.dump(out, f)
            os.replace(tmp, os.path.join(ctl, name + ".json"))


if __name__ == "sitecustomize" and os.environ.get("LEAKCHECK_CTL"):
    start(os.environ.get("LEAKCHECK_ROOT"))
    threading.Thread(target=_serve_loop, args=(os.environ["LEAKCHECK_CTL"],), daemon=True).start()
