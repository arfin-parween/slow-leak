#!/usr/bin/env python3
"""Find memory that grows with every request and never comes back.

  python leakcheck.py --serve "python app.py --port {port}" \\
      --request "GET /report?user=u{i}" --request 'POST /events {"user": "u{i}"}' \\
      [-n 6000] [--samples 12] [--warmup 300] [--concurrency 4] [--trace]

  python leakcheck.py --base http://127.0.0.1:8000 --pid 4242 --request "GET /items?page={i%50}"

  python leakcheck.py --py mymodule:handle --args '{"user": "u{i}"}' [-n 20000]

It warms the server up, then sends N requests in rounds and reads the server's memory (RSS of the process
and its children; private bytes on Windows) after each round. Memory that keeps rising round after round is a leak; memory that
rises and then levels off is a cache filling up or warm-up.

{i} in a request is the request number, {i%K} the number modulo K (e.g. 200 carts updated many times).
A request is "METHOD /path [JSON body]". Several --request are used in turn.

--trace (Python servers, or --py) also runs tracemalloc inside the program and reports the containers that
kept growing (with names like app._report_cache or app.bus._subscribers) and the source lines that
allocated the memory still alive at the end. Memory numbers include tracemalloc's own overhead then.

Exit status: 0 if memory is flat or levels off, 1 if it keeps growing, 2 on a setup problem.
"""
import argparse
import ctypes
import http.client
import importlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MB = 1024 * 1024


# ---------------------------------------------------------------- process memory (stdlib only)

def _win_tree_rss(root_pid):
    from ctypes import wintypes as wt
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PE32(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                    ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD), ("szExeFile", ctypes.c_char * 260)]

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t), ("PrivateUsage", ctypes.c_size_t)]

    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    children = {}
    pe = PE32()
    pe.dwSize = ctypes.sizeof(PE32)
    ok = k32.Process32First(snap, ctypes.byref(pe))
    while ok:
        children.setdefault(pe.th32ParentProcessID, []).append(pe.th32ProcessID)
        ok = k32.Process32Next(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    pids, todo = [], [root_pid]
    while todo:
        p = todo.pop()
        if p in pids:
            continue
        pids.append(p)
        todo.extend(children.get(p, []))
    total = 0
    k32.OpenProcess.restype = wt.HANDLE
    for p in pids:
        h = k32.OpenProcess(0x1000 | 0x0010, False, p)
        if not h:
            continue
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        if k32.K32GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
            total += c.PrivateUsage  # private bytes: Windows trims the working set, so RSS jumps around
        k32.CloseHandle(h)
    return total


def _proc_tree_rss(root_pid):
    kids = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % d) as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
            kids.setdefault(ppid, []).append(int(d))
        except (OSError, ValueError, IndexError):
            pass
    total, seen, todo = 0, set(), [root_pid]
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        todo.extend(kids.get(p, []))
        try:
            with open("/proc/%d/status" % p) as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1]) * 1024
        except OSError:
            pass
    return total


def _ps_tree_rss(root_pid):
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,rss="], capture_output=True, text=True).stdout
    rows = [tuple(int(x) for x in l.split()) for l in out.splitlines() if len(l.split()) == 3]
    kids = {}
    rss = {}
    for pid, ppid, r in rows:
        kids.setdefault(ppid, []).append(pid)
        rss[pid] = r * 1024
    total, seen, todo = 0, set(), [root_pid]
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        todo.extend(kids.get(p, []))
        total += rss.get(p, 0)
    return total


def tree_rss(pid):
    if os.name == "nt":
        return _win_tree_rss(pid)
    if os.path.isdir("/proc/self"):
        return _proc_tree_rss(pid)
    return _ps_tree_rss(pid)


# ---------------------------------------------------------------- requests

_IDX = re.compile(r"\{i(?:%(\d+))?\}")


def fill(text, i):
    return _IDX.sub(lambda m: str(i % int(m.group(1))) if m.group(1) else str(i), text)


def parse_request(spec):
    parts = spec.strip().split(None, 2)
    if len(parts) < 2:
        raise SystemExit("bad --request %r: expected 'METHOD /path [body]'" % spec)
    method, path = parts[0].upper(), parts[1]
    body = parts[2] if len(parts) > 2 else None
    return method, path, body


class Client:
    def __init__(self, host, port, specs, headers, timeout):
        self.host, self.port, self.specs, self.headers, self.timeout = host, port, specs, headers, timeout
        self.statuses = {}
        self.errors = []
        self.lock = threading.Lock()

    def one(self, i):
        method, path, body = self.specs[i % len(self.specs)]
        path = fill(path, i)
        data = fill(body, i).encode() if body is not None else None
        hdrs = dict(self.headers)
        if data is not None:
            hdrs.setdefault("Content-Type", "application/json")
        try:
            for attempt in range(8):
                try:
                    c = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
                    c.request(method, path, body=data, headers=hdrs)
                    break
                except OSError as e:
                    # out of local ports (many short connections in TIME_WAIT): wait and retry
                    if (getattr(e, "winerror", None) == 10048 or e.errno in (98, 99)) and attempt < 7:
                        c.close()
                        time.sleep(0.25 * (attempt + 1))
                        continue
                    raise
            r = c.getresponse()
            r.read()
            c.close()
            key = str(r.status)
        except Exception as e:
            key = type(e).__name__
            with self.lock:
                if len(self.errors) < 3:
                    self.errors.append("%s %s: %s" % (method, path, e))
        with self.lock:
            self.statuses[key] = self.statuses.get(key, 0) + 1

    def run(self, start, count, concurrency):
        nxt = [start]
        end = start + count
        lock = threading.Lock()

        def worker():
            while True:
                with lock:
                    i = nxt[0]
                    if i >= end:
                        return
                    nxt[0] += 1
                self.one(i)

        ts = [threading.Thread(target=worker) for _ in range(concurrency)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_port(host, port, proc, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            socket.create_connection((host, port), timeout=0.5).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


def start_server(cmd, port, env):
    cmd = cmd.replace("{port}", str(port))
    argv = shlex.split(cmd, posix=os.name != "nt")
    if os.name == "nt":
        argv = [a.strip('"') for a in argv]
        exe = shutil.which(argv[0])
        if exe:
            argv[0] = exe
    kw = {"env": env, "stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE}
    if os.name != "nt":
        kw["start_new_session"] = True
    return subprocess.Popen(argv, **kw), cmd


def stop_server(proc):
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


# ---------------------------------------------------------------- analysis

def fmt_mb(b):
    return "%.1f MB" % (b / MB)


def fmt_size(b):
    a = abs(b)
    if a >= 1024 ** 3:
        s = "%.1f GB" % (a / 1024 ** 3)
    elif a >= MB:
        s = "%.1f MB" % (a / MB)
    elif a >= 1024:
        s = "%.1f KB" % (a / 1024)
    else:
        s = "%d B" % a
    return ("-" if b < 0 else "") + s


def slope(points):
    n = len(points)
    if n < 2:
        return 0.0
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    den = sum((x - mx) ** 2 for x, _ in points)
    return sum((x - mx) * (y - my) for x, y in points) / den if den else 0.0


def verdict(points, min_mb):
    """points: [(requests_done, bytes)] after warm-up. Returns (kind, per_request_bytes, detail)."""
    first, last = points[0][1], points[-1][1]
    growth = last - first
    mid = len(points) // 2
    first_half = points[mid][1] - first
    second_half = last - points[mid][1]
    per = slope(points)
    big = growth > max(min_mb * MB, 0.10 * first)
    if not big:
        return "flat", per, "memory stayed within %s of where it started" % fmt_size(max(min_mb * MB, 0.10 * first))
    # still rising in the last part?
    tail = points[-max(3, len(points) // 3):]
    tail_per = slope(tail)
    if second_half < 0.25 * max(first_half, 1) or tail_per < 0.2 * per:
        return "plateau", per, "rose by %s, then leveled off" % fmt_size(growth)
    return "leaking", tail_per if tail_per > 0 else per, "still growing at the end, no plateau"


def split_growing(cs):
    growing, stopped = [], []
    for c in cs:
        m = c.get("mid")
        if m is not None and (c["after"] - m) < max(10, 0.25 * (m - c["before"])):
            stopped.append(c)
        else:
            growing.append(c)
    return growing, stopped


def print_trace(rep):
    if not rep:
        return
    if "error" in rep:
        print("\nTracing failed inside the program: %s" % rep["error"])
        return
    print("\nWhat grew inside the program (tracemalloc + gc):")
    cs = rep.get("containers") or []
    growing, stopped = split_growing(cs)
    w = max([len(c["name"]) for c in cs] or [0])

    def show(c):
        unit = "entries" if c["type"] in ("dict", "cache") else "items"
        mid = " -> %s" % format(c["mid"], ",") if c.get("mid") is not None else ""
        print("    %-*s  %-5s  %s%s -> %s %s" % (w, c["name"], c["type"], format(c["before"], ","), mid,
                                               format(c["after"], ","), unit))
        if c.get("items"):
            print("    %-*s  last: %s" % (w, "", "; ".join(c["items"][-2:])[:90]))

    if growing:
        print("  containers still growing (start -> halfway -> end)")
        for c in growing:
            show(c)
    if stopped:
        print("  grew, then stopped (bounded, probably fine)")
        for c in stopped:
            show(c)
    if not cs:
        print("  no named container grew (look at the lines below)")
    ls = rep.get("lines") or []
    if ls:
        print("  lines that allocated memory still alive at the end")
        for l in ls:
            via = ""
            if l.get("via"):
                via = "  <- " + ", ".join("%s:%d" % tuple(v) for v in l["via"])
            print("    %9s  %s:%d  %s()  %s%s" % ("+" + fmt_size(l["size"]), l["file"], l["line"], l["func"],
                                                l["code"][:60], via))


# ---------------------------------------------------------------- modes

def run_http(a):
    specs = [parse_request(s) for s in a.request]
    headers = dict(h.split(":", 1) for h in a.header)
    headers = {k.strip(): v.strip() for k, v in headers.items()}
    proc = None
    ctl = None
    if a.serve:
        port = free_port()
        env = dict(os.environ)
        if a.trace:
            ctl = tempfile.mkdtemp(prefix="leakcheck-")
            shutil.copy(os.path.join(HERE, "_leaktrace.py"), os.path.join(ctl, "sitecustomize.py"))
            env["PYTHONPATH"] = ctl + os.pathsep + env.get("PYTHONPATH", "")
            env["LEAKCHECK_CTL"] = ctl
            env["LEAKCHECK_ROOT"] = os.getcwd()
        proc, shown = start_server(a.serve, port, env)
        host = "127.0.0.1"
        if not wait_port(host, port, proc):
            err = proc.stderr.read().decode(errors="replace")[-800:] if proc.poll() is not None else ""
            stop_server(proc)
            print("Server did not start listening on port %d.\n%s" % (port, err))
            return 2
        pid = proc.pid
        print("Server: %s  (pid %d)" % (shown, pid))
    else:
        m = re.match(r"https?://([^/:]+)(?::(\d+))?", a.base or "")
        if not m or not a.pid:
            print("Give --serve, or --base URL with --pid of the server process.")
            return 2
        host, port, pid = m.group(1), int(m.group(2) or 80), a.pid
        print("Server: %s  (pid %d)" % (a.base, pid))

    client = Client(host, port, specs, headers, a.timeout)
    try:
        client.run(10 ** 9, a.warmup, a.concurrency)  # warm-up with numbers far from the measured ones
        time.sleep(0.3)
        if ctl:
            if not _ctl_call(ctl, "base", 60):
                print("--trace: the server didn't answer (is it a Python program? does it use sitecustomize?)")
                ctl = None
        base = tree_rss(pid)
        print("Warm-up: %s requests. Memory %s.\n" % (format(a.warmup, ","), fmt_mb(base)))
        print("  requests     memory     change")
        print("  %8s  %9s" % (0, fmt_mb(base)))
        points = [(0, base)]
        step = max(1, a.n // a.samples)
        done = 0
        t0 = time.time()
        mid_sent = False
        while done < a.n:
            k = min(step, a.n - done)
            client.run(done, k, a.concurrency)
            done += k
            if ctl and not mid_sent and done >= a.n // 2:
                mid_sent = True
                _ctl_call(ctl, "mid", 60)
            time.sleep(0.2)
            m = tree_rss(pid)
            points.append((done, m))
            print("  %8s  %9s  %9s" % (format(done, ","), fmt_mb(m), ("+" if m >= base else "") + fmt_size(m - base)))
            if proc is not None and proc.poll() is not None:
                print("\nThe server exited.")
                break
        elapsed = time.time() - t0
        rep = None
        if ctl:
            rep = _ctl_call(ctl, "end", 180)
    finally:
        stop_server(proc)
    return report(a, points, client, elapsed, rep)


def _ctl_call(ctl, name, timeout):
    open(os.path.join(ctl, name + ".req"), "w").close()
    out = os.path.join(ctl, name + ".json")
    end = time.time() + timeout
    while time.time() < end:
        if os.path.exists(out):
            with open(out) as f:
                return json.load(f)
        time.sleep(0.1)
    return None


def report(a, points, client, elapsed, rep):
    total = sum(client.statuses.values()) - a.warmup if client else a.n
    kind, per, detail = verdict(points, a.min_mb)
    print()
    if kind == "leaking":
        unit = "call" if a.py else "request"
        print("LEAKING: about +%s per %s, %s." % (fmt_size(per), unit, detail))
        print("  At 1,000,000 %ss: about +%s." % (unit, fmt_size(per * 1_000_000)), end="")
        if per > 0:
            left = a.limit * MB - points[-1][1]
            if left > 0:
                print(" A worker with %d MB fills up after about %s more %ss." % (
                    a.limit, format(int(left / per), ","), unit))
            else:
                print(" Already past the %d MB limit." % a.limit)
        else:
            print()
    elif kind == "plateau":
        print("LEVELS OFF: %s (a cache filling up or warm-up, not a leak; check it has a size limit)." % detail)
    else:
        print("FLAT: %s over %s %s." % (detail, format(points[-1][0], ","), "calls" if a.py else "requests"))
    if client:
        bad = {k: v for k, v in client.statuses.items() if not k.startswith("2")}
        if bad:
            print("Not 2xx: %s" % ", ".join("%sx %s" % (v, k) for k, v in sorted(bad.items())))
            for e in client.errors:
                print("  " + e)
        else:
            print("Responses: all %s OK (%.0f requests/s)." % (format(max(total, 0), ","),
                                                               points[-1][0] / elapsed if elapsed else 0))
    print_trace(rep)
    still = split_growing(rep.get("containers") or [])[0] if rep and "error" not in rep else []
    if still and kind != "leaking":
        print("\nMemory looks %s, but %d container%s still growing with every %s (%s)."
              % ("flat" if kind == "flat" else "level", len(still), " is" if len(still) == 1 else "s are",
                 "call" if a.py else "request", ", ".join(c["name"] for c in still)))
        print("The allocator is reusing freed memory for now. It's a leak: fix it, or run longer (-n) to see it.")
        kind = "leaking"
    if a.json_out:
        with open(a.json_out, "w") as f:
            json.dump({"verdict": kind, "per_request": per, "points": points, "trace": rep,
                       "statuses": client.statuses if client else None}, f, indent=1)
    return 1 if kind == "leaking" else 0


def run_py(a):
    sys.path.insert(0, os.getcwd())
    sys.path.insert(0, HERE)
    import _leaktrace
    mod, _, fn = a.py.partition(":")
    func = getattr(importlib.import_module(mod), fn)
    args = a.args or "{}"
    call = lambda i: func(**json.loads(fill(args, i)))
    import gc
    for i in range(a.warmup):
        call(10 ** 9 + i)
    _leaktrace.start(os.getcwd())
    _leaktrace.mark_base()
    import tracemalloc
    gc.collect()
    base = tracemalloc.get_traced_memory()[0]
    print("Calling %s %s times (memory traced by tracemalloc, after a warm-up of %d).\n" % (
        a.py, format(a.n, ","), a.warmup))
    print("     calls     memory     change")
    print("  %8s  %9s" % (0, fmt_size(0)))
    points = [(0, base)]
    step = max(1, a.n // a.samples)
    done = 0
    mid_done = False
    t0 = time.time()
    while done < a.n:
        k = min(step, a.n - done)
        for i in range(done, done + k):
            call(i)
        done += k
        if not mid_done and done >= a.n // 2:
            mid_done = True
            _leaktrace.mark_mid()
        gc.collect()
        m = tracemalloc.get_traced_memory()[0]
        points.append((done, m))
        print("  %8s  %9s  %9s" % (format(done, ","), fmt_size(m), ("+" if m >= base else "") + fmt_size(m - base)))
    rep = _leaktrace.report()
    return report(a, points, None, time.time() - t0, rep)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_argument_group("what to call")
    g.add_argument("--serve", help="command that starts the server ({port} is replaced by a free port)")
    g.add_argument("--base", help="URL of a server that is already running (with --pid)")
    g.add_argument("--pid", type=int, help="pid of the running server, to read its memory")
    g.add_argument("--request", action="append", default=[], help="'METHOD /path [JSON body]' ({i}, {i%%K})")
    g.add_argument("--header", action="append", default=[], help="'Name: value' (repeatable)")
    g.add_argument("--py", help="module:function to call in-process instead of a server")
    g.add_argument("--args", help="--py: JSON object of keyword arguments ({i}, {i%%K})")
    ap.add_argument("-n", type=int, default=6000, help="requests to measure (default 6000)")
    ap.add_argument("--samples", type=int, default=12, help="memory readings (default 12)")
    ap.add_argument("--warmup", type=int, default=300, help="requests before the first reading (default 300)")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=10)
    ap.add_argument("--trace", action="store_true", help="Python servers: name what grew (tracemalloc + gc)")
    ap.add_argument("--min-mb", type=float, default=5, help="growth below this is noise (default 5 MB)")
    ap.add_argument("--limit", type=int, default=512, help="worker memory limit for the estimate (MB, default 512)")
    ap.add_argument("--json-out", help="write the readings and findings as JSON")
    a = ap.parse_args(argv)
    if a.py:
        if a.min_mb == 5:
            a.min_mb = 1
        return run_py(a)
    if not a.request:
        ap.error("give at least one --request (or --py)")
    return run_http(a)


if __name__ == "__main__":
    sys.exit(main())
