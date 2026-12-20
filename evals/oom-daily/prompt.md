---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

our image api (images_api.py) gets OOMKilled roughly once a day and kubernetes restarts it. memory graph is a straight line up. tests pass. can you find out why and fix it? traffic is mostly the pro and team keys, millions of different image ids

Input files: images_api.py, test_images_api.py
