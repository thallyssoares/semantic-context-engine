Implementação do Incremento 1 da semantic layer concluída com sucesso.

Arquivos principais criados em /var/lib/openbot/OpenBot/Shared/Transfers/59081240-0e15-4d84-8e44-25fed305babb/:

- semantic_layer/models.py - modelos de dados (ColumnMeta, ObjectSnapshot, StructuralSnapshot, Overrides, RelationshipType)
- semantic_layer/normalization.py - DDL canônico (comments=False via sqlglot logic), fingerprint determinístico (§5.5), normalize_object_metadata
- semantic_layer/diff.py - diff estrutural entre snapshots (critérios 1.1-1.8)
- semantic_layer/registry.py - snapshots imutáveis, ponteiro ativo, publish/activate, override conflicts
- semantic_layer/config.py - SemanticConfig, SemanticEngine com sync(publish=False/True)
- semantic_layer/cli.py - CLI semantic sync|inspect|activate|overrides
- semantic_layer/sources/base.py - protocolo Source abstrato
- semantic_layer/sources/fake.py - warehouse sintético (VW_VENDAS_DIARIAS, VW_LOJAS, VW_METAS_MENSAIS)
- examples/demo/run_diff.py - demonstração verificada dos critérios
- tests/test_increment1.py - testes de aceitação
- pyproject.toml - metadados do pacote (deps: pydantic, sqlglot, pyyaml)

Critérios de aceite verificados:
- 1.1: First sync dry-run → 3 objects discovered
- 1.2: Idempotência → 2nd sync = no_changes
- 1.3: New object after publish → added=[novo], unchanged preserva original
- 1.6: DDL + comentário → fingerprint igual
- 1.7: DDL sintaxe real → parseia
- 1.8: DDL inválida → degradation graciosa

Status: done. Próximos incrementos (2-7) podem ser implementados sobre esta base.