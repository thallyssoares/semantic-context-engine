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

## CI and platform support

GitHub Actions runs full pytest discovery, builds a wheel and source distribution,
then installs each artifact in a separate virtual environment outside the checkout.
The workflow targets Python 3.10–3.13 on Ubuntu; those matrix entries are configured
but still need an Actions run to verify.
The consumer smoke check imports the packaged D33 instruction resource and the
optional DuckDB dependency without `PYTHONPATH` or editable installs. The local
registry uses POSIX `fcntl.flock` for publication locking, so this implementation
currently requires a POSIX platform; Windows is not covered or claimed as supported.

## Quickstart with demo (isolated storage)

The demo uses an internal `TemporaryDirectory` and does not persist in `~/.semantic_layer`:

```bash
python3 examples/demo/run_diff.py
```
# DuckDB com conexão da aplicação

DuckDB é um extra opcional; a biblioteca não cria nem fecha a conexão. Instale
`semantic-layer[duckdb]` no consumidor e injete uma conexão DB-API já aberta.
Para o enriquecimento, injete também um adaptador `StructuredLLM`; nenhum SDK
de modelo faz parte do núcleo:

```python
import duckdb
from semantic_layer import SemanticEngine, DeterministicFakeLLM, StructuredLLM
from semantic_layer.config import SemanticConfig
from semantic_layer.sources.duckdb import DuckDBSource

objects = [
    {"key": "sales", "fqn": "main.sales"},
    {"key": "stores", "fqn": "main.stores"},
]
connection = duckdb.connect("analytics.duckdb", read_only=True)
config = SemanticConfig({"namespace": "analytics", "source": {"type": "duckdb"},
                         "objects": objects,
                         "storage": {"uri": "./semantic-catalog"}})
engine = SemanticEngine(config, source=DuckDBSource(connection, objects),
                        llm=DeterministicFakeLLM())  # substitua por seu adapter
preview = engine.sync(enrich=True)               # dry-run; não grava catálogo
published = engine.sync(publish=True, enrich=True)  # publicador autorizado
view = engine.load_active()
semantic = engine.load_semantic()
# Fechamento pertence ao consumidor: connection.close()
```

Somente os `objects` fornecidos ao `DuckDBSource` podem ser descritos. FQNs
aceitam `tabela`, `schema.tabela` ou `catalog.schema.tabela`; formas curtas
são aceitas somente quando resolvem para um único catálogo conectado, e
homônimos geram erro explícito pedindo o FQN completo. O adapter lê
colunas, tipos e comentários; DDL de views é best-effort pelo catálogo DuckDB.
Ele não lê linhas cruas; ao chamar `sync(enrich=True)`, valida o grão com
consultas agregadas. Configure `enrichment.query_budget_per_object` (padrão 2)
para limitar essas consultas. Sem capacidade de agregação, o grão é marcado
como `unverified` com limitação explícita. Tabelas físicas não têm DDL retornado
pelo adapter e registram essa indisponibilidade.

## Demonstração vertical sintética

`examples/demo/run_vertical.py` executa uma demonstração completa e isolada:
DuckDB em memória (`sales`, `stores`, `monthly_targets`, `events`), catálogo
estrutural, fake `StructuredLLM`, validação agregada de grão e relações,
override humano, publicação versionada e leitura com `load_view` como
consumidor. Não usa dados reais nem um provedor LLM. Instale o extra DuckDB e
rode:

```bash
python -m pip install '.[duckdb]'
python examples/demo/run_vertical.py
```

O helper `append_tool_instructions(prompt, tool_enabled=...)` carrega o bloco
D33 empacotado. O consumidor deve passar `True` somente se a ferramenta estiver
na lista final habilitada; com `False`, o prompt original é devolvido sem
alteração.

Este incremento não implementa inferência de discriminadores nem hierarquias.
