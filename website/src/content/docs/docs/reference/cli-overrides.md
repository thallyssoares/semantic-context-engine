---
title: semantic overrides pull and push
description: Transfer review overrides using the 0.3.0a1 CLI.
---

# semantic overrides pull and push

The exact command forms from the 0.3.0a1 parser are:

```text
semantic overrides pull FILE
semantic overrides push FILE
```

Each subcommand accepts one positional `file`. `pull` exports the configured registry’s override document; `push` imports the named file and can change stored override state. Validate the target namespace and file before pushing. Use `semantic overrides --help` and subcommand help for localized details. This reference does not execute either command.
