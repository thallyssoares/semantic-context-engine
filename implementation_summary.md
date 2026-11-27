Implementação do Incremento 1 da semantic layer concluída com sucesso.

Arquivos criados/modificados:
- pyproject.toml - configuração do pacote
- semantic_layer/__init__.py - pacote Python
- semantic_layer/models.py - modelos ColumnMeta, ObjectSnapshot, StructuralSnapshot, Overrides
- semantic_layer/normalization.py - DDL canônico (comments=False), fingerprint (§5.5), normalize_object_metadata
- semantic_layer/diff.py - diff estrutural entre snapshots (aceite 1.1-1.8)
- semantic_layer/registry.py - snapshots imutáveis, ponteiro ativo, publish, activate, override conflicts
- semantic_layer/config.py - SemanticConfig, SemanticEngine com sync(publish=False/True)
- semantic_layer/cli.py - CLI semantic sync|inspect|activate|overrides
- semantic_layer/sources/base.py - protocolo Source abstrato
- semantic_layer/sources/fake.py - warehouse sintético (VW_VENDAS_DIARIAS, VW_LOJAS, VW_METAS_MENSAIS)
- examples/demo/run_diff.py - demonstração verificada dos critérios 1.1-1.3 e 1.2
- tests/test_increment1.py - testes de aceitação

Critérios verificados: 1.1 (dry-run first sync), 1.2 (idempotência), 1.3 (novo objeto preserva discovered_at), 1.6 (DDL+comentário → fingerprint igual), 1.7 (DDL sintaxe real), 1.8 (DDL inválida → degradation graciosa), 1.9 (VariantKey structure).

Todos os testes manuais passaram. O código roda com stdlib Python apenas (pydantic/sqlglot/pyyaml declarados no pyproject.toml para quando disponíveis).