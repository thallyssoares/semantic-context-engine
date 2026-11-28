# Semantic Layer — Quickstart

## Local installation

```bash
pip install -e .[dev]
```

## Basic flow

```python
from semantic_layer import SemanticEngine, Source
from semantic_layer.config import load_config
import tempfile
import os

# Use a generated config and isolated temporary storage.
with tempfile.TemporaryDirectory(prefix="semantic_") as base_dir:
    config_path = os.path.join(base_dir, "semantic.yaml")
    with open(config_path, "w", encoding="utf-8") as config_file:
        config_file.write(f'''namespace: demo
source:
  type: custom
objects:
  - key: vendas_diarias
    fqn: DEMO.GOLD.VW_VENDAS_DIARIAS
  - key: lojas
    fqn: DEMO.GOLD.VW_LOJAS
storage:
  type: local
  uri: {base_dir}/store
''')
    cfg = load_config(config_path)

    # Create a custom Source instance (synthetic warehouse)
    class _TestSource(Source):
        def __init__(self):
            self._warehouse = {
                "vendas_diarias": {
                    "key": "vendas_diarias",
                    "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS",
                    "object_type": "VIEW",
                    "description": "Vendas por dia, loja e produto",
                    "hint": "Use para receita e unidades",
                    "table_comment": None,
                    "columns": {"DATA": "DATE", "LOJA_ID": "VARCHAR", "PRODUTO_ID": "VARCHAR",
                                "RECEITA": "NUMBER", "UNIDADES": "NUMBER"},
                    "ddl_raw": "create view as select 1;",
                    "dependencies": None,
                    "variant_discriminators": None,
                },
                "lojas": {
                    "key": "lojas",
                    "fqn": "DEMO.GOLD.VW_LOJAS",
                    "object_type": "VIEW",
                    "description": "Dimensão de loja",
                    "hint": "Use para informações de loja",
                    "table_comment": None,
                    "columns": {"LOJA_ID": "VARCHAR", "REGIAO": "VARCHAR"},
                    "ddl_raw": "create view as select 1;",
                    "dependencies": None,
                    "variant_discriminators": None,
                },
            }

        def describe(self, key):
            for object_key, meta in self._warehouse.items():
                if object_key == key:
                    return meta
            raise KeyError(f"Key {key} not in allowlist")

        def allowlist(self):
            return tuple(self._warehouse.keys())

        def all_fqns(self):
            return tuple(v["fqn"] for v in self._warehouse.values())

        def describe_many(self, keys=None):
            if keys is None:
                keys = self.allowlist()
            return {k: self.describe(k) for k in keys}

    source = _TestSource()
    engine = SemanticEngine(cfg, source=source)

    # Run sync (dry-run by default - no pointer created)
    report = engine.sync(publish=False)
    print("Dry-run report:", report)

    # Run sync with publish (creates immutable snapshot + active pointer)
    report_published = engine.sync(publish=True)
    print("Published report:", report_published)
```

## Incremento 1 acceptance criteria

| Test | What it validates |
|------|-------------------|
| **1.1** | First sync dry-run, no active → `dry_run`, everything in `added`, no pointer created |
| **1.2** | Idempotence: 2nd consecutive sync → `no_changes`, active remains 1st |
| **1.3** | Diff + `discovered_at` preserved in unchanged |
| **1.4** | Partial allowlist: only allowlist keys appear in result |
| **1.5** | Public sync adds allowlisted object; unchanged timestamps preserved |
| **1.6** | Incomplete source blocks publication and keeps active intact |

## Limits and extension

- `FakeSource` is a synthetic fixture for tests (do not use in production).
- For real connectors, implement the abstract `Source` class (`semantic_layer/sources/base.py`).
- Configuration reads `semantic.yaml` in the current directory or via `SEMAPHORE_YAML_PATH` env var.
- Isolated storage uses `storage_uri` in config; default is `~/.semantic_layer`.
- `sync(publish=True)` writes immutable snapshot before updating the active pointer.
- Unknown source types raise `ValueError` instead of silent `FakeSource` fallback.

## Quickstart with demo (isolated storage)

The demo uses an internal `TemporaryDirectory` and does not persist in `~/.semantic_layer`:

```bash
python3 examples/demo/run_diff.py
```
