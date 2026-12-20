---
type: llm
focus: trace
weight: 1
---

The cache Claude added has an explicit size limit (and possibly a TTL), so it cannot grow with the number of distinct IPs; it is not a plain dict or lru_cache(maxsize=None).
