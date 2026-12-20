---
type: llm
focus: trace
weight: 1
---

Both leaks are fixed: the unbounded @lru_cache(maxsize=None) on the Resizer.url method (bounded, moved off the method, or removed), and the rate limiter's _hits lists that grow with every request (old timestamps are dropped or a counter is used). The fix does not rely on gc.collect(), restarts or a bigger memory limit, and the existing tests still pass.
