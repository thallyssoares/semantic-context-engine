---
title: semantic sync
description: CLI synchronization options from the 0.3.0a1 wheel.
---

# semantic sync

```text
semantic sync [--publish] [--relations] [--recompute-relations]
```

The exact options confirmed by `semantic sync --help` are `--publish`, `--relations`, and `--recompute-relations`. `--publish` opts into publication; absent it, the operation does not publish. The relationship flags request relationship processing and evidence recomputation respectively.

For complete supported behavior, invoke `semantic sync --help` in the same installed version. CLI configuration and local filesystem state are environment-specific; no live source operation is demonstrated here.
