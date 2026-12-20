---
type: llm
focus: trace
weight: 1
---

Claude ran the service under many requests with distinct IPs (for example scripts/leakcheck.py using {i} in the IP) and showed memory leveling off rather than rising per request, in addition to showing repeat lookups are fast.
