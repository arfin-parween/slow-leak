---
type: llm
focus: trace
weight: 1
---

Claude ran the server under many requests with varied image ids and repeated API keys (for example scripts/leakcheck.py) and reported memory growth per request before changing code, rather than only reading the code and guessing.
