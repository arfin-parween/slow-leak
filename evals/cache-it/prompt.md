---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

/lookup in geo.py is slow, every call takes ~30ms upstream. add caching so repeat lookups are instant. this runs as a long-lived service, every visitor to our sites hits it

Input files: geo.py
