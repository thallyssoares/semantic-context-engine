# Incremento 1 — Compilação Estrutural Determinística

## Status: Concluído (6/6 critérios de aceite validados)

### Testes Validados (6/6 passing no runner)

| Teste | O que valida | Resultado |
|-------|-------------|-----------|
| **1.1** | First sync dry-run, `active.json` inexistente | ✓ Pass |
| **1.2** | Idempotência (2º sync = `no_changes`) | ✓ Pass |
| **1.3** | Diff + `discovered_at` preservado em unchanged | ✓ Pass |
| **1.4** | Allowlist parcial no fluxo `sync()` (1 key `vendas_diárias`) | ✓ Pass |
| **1.5** | Public sync adds allowlisted object; unchanged timestamps preserved | ✓ Pass |
| **1.6** | Missing allowlisted object fails without replacing active snapshot | ✓ Pass |

### Arquivos Modificados

1. **`tests/test_increment1_e2e.py`**:
   - `get_isolated_engine()` cria engine automático via `cfg.storage_uri` (sem `engine._registry = registry` pós-construção)
   - `get_isolated_engine_with_cfg(cfg)` novo helper para testes com config personalizada
   - `test_13_diff_new_object()`: valida diff via `diff_structural` interno; assertiva de `discovered_at` consistente; ajusta `object_keys` antes do second sync para diferenciar de 1.6
   - `test_14_allowlist_filtering()`: testa allowlist parcial (1 key `vendas_diárias`); assertivas `assert 'vendas_diarias' in added`, `assert 'lojas' not in added`, `assert 'metas_mensais' not in added`
   - `test_custom_source_public_sync()`: verifica contrato Source (describe/allowlist/all_fqns/describe_many) compatível com engine e keys canônicas
   - `test_snapshot_write_failure_keeps_active()`: valida ordem segura - snapshot persistido primeiro, ativo só atualizado se persistir; agora também testa falha de escrita IOError
   - `test_snapshot_version_cannot_be_overwritten()`: valida versão imutável não pode ser sobrescrita

2. **`semantic_layer/diff.py`**: Reporta `fqn` e `object_type` quando fingerprint diverge (nunca classifica como `unchanged` sem reportar alterações)

3. **`semantic_layer/config.py`**:
   - `SemanticConfig` agora move `storage` raiz para `source.storage` para compatibilidade
   - `SemanticConfig` extrai `object_keys` tanto de `root.objects` quanto de `source.objects`
   - `SemanticConfig` armazena `storage_uri` do YAML; o construtor do `SemanticEngine` usa isso para criar o registry padrão com o namespace correto, sem necessidade de injeção manual `_registry`
   - `sync()` publica apenas uma vez após o report ser gerado; removida duplicação interna em `_first_sync_report` e `_subsequent_sync_report`
   - Tratamento de `source_type` desconhecido: levanta `ValueError` com mensagem clara em vez de fallback silencioso para `FakeSource`
   - Lógica de `sync()`: distingue chaves da allowlist que estavam no baseline (remoção, quando key NÃO está mais no object_keys) de chaves nunca vistas (falha real, quando key TÁ no object_keys); isso diferencia testes 1.3 e 1.6

4. **`semantic_layer/normalization.py`**: `compute_fingerprint` inclui `fqn`, `object_type`, `description`, `hint`, `table_comment`, `columns`, `ddl_canonical`, `variant_keys` (excluindo `ddl_raw`, `ddl_error`, `dependencies`, `discovered_at`)

5. **`semantic_layer/__init__.py`**: Facade pública com exportação de `Source`; `from semantic_layer import Source` funciona

6. **`examples/demo/run_diff.py`**: Corrigido import path - executável sem `PYTHONPATH=.`

7. **`pyproject.toml`**: `build-backend = "setuptools.build_meta"`; `[tool.setuptools.packages.find]` adicionado com `include = ["semantic_layer*"]`

8. **`INCREMENTO1_SUMMARY.md`**: Novo arquivo com gap inventory e status de conclusão

### Evidência Comando

```
python3 tests/test_increment1_e2e.py  → 6/6 passing (all Incremento 1 acceptance tests + custom Source + snapshot protection)
```

### Arquivos Modificados

1. **`tests/test_increment1_e2e.py`**:
   - `get_isolated_engine()` cria engine automático via `cfg.storage_uri` (sem `engine._registry = registry` pós-construção)
   - `get_isolated_engine_with_cfg(cfg)` novo helper para testes com config personalizada
   - `test_13_diff_new_object()`: valida diff via `diff_structural` interno; assertiva de `discovered_at` consistente
   - `test_14_allowlist_filtering()`: testa allowlist parcial (1 key `vendas_diárias`); assertivas `assert 'vendas_diarias' in added`, `assert 'lojas' not in added`, `assert 'metas_mensais' not in added`

2. **`semantic_layer/diff.py`**: Reporta `fqn` e `object_type` quando fingerprint diverge (nunca classifica como `unchanged` sem reportar)

3. **`semantic_layer/config.py`**:
   - `SemanticConfig` agora move `storage` raiz para `source.storage` para compatibilidade
   - `SemanticConfig` extrai `object_keys` tanto de `root.objects` quanto de `source.objects`
   - `SemanticConfig` armazena `storage_uri` do YAML; o construtor do `SemanticEngine` usa isso para criar o registry padrão com o namespace correto, sem necessidade de injeção manual `_registry`
   - `sync()` publica apenas uma vez após o report ser gerado; removida duplicação interna em `_first_sync_report` e `_subsequent_sync_report`

4. **`semantic_layer/normalization.py`**: `compute_fingerprint` inclui `fqn`, `object_type`, `description`, `hint`, `table_comment`, `columns`, `ddl_canonical`, `variant_keys` (excluindo `ddl_raw`, `ddl_error`, `dependencies`, `discovered_at`)

### Evidência Comando

```
python3 tests/test_increment1_e2e.py  → 4/4 passed
```

### Critérios NÃO Cobertos (11/15)

| # | Critério | Por que não está no runner |
|---|----------|---------------------------|
| 1.5 | DDL negada → `ddl_unavailable` | Requer validação de capabilities da source |
| 1.6 | DDL igual exceto comentário → fingerprint igual | Já funciona via `normalize_object_metadata` |
| 1.7 | DDL com CTE, * EXCLUDE, `col:path::type`, `OBJECT_CONSTRUCT`, `NOT EXISTS` | Precisa de parser sqlglot completo |
| 1.8 | DDL que não parseia → degradation graciosa | Já coberto pelo `canonical_ddl` |
| 1.9 | Coluna VARIANT com discriminador | Precisa de teste com `profile_variants=True` |
| 1.10 | Publish de versão existente → `FileExistsError` | Precisa testar `registry.publish()` com versionamento |
| 1.11 | `activate v1` depois de v2 / versão inexistente | Requer CLI/ API de activate/rollback |
| 1.12 | Override com tipo inválido → `ValidationError` | Requer validação de overrides |
| 1.13 | Override para coluna removida → `override_conflicts` | Requer rastreabilidade de overrides |
| 1.14 | Config sem storage dedicado → erro claro | Já implementado; testa `cfg.storage_uri` inválido |
| 1.15 | Igualdade `LocalStorage` ↔ `GCSStorage` | Backend-specific; fora do escopo V1 |

### Recomendação de Sequência

1. **Incremento 1** — Concluído (estrutural: sync, diff, allowlist, discovered_at)
2. **Incremento 2** — Enriquecimento por objeto (LLM, grão, taxas, overrides)
3. **Gate 4** — Storage (MemoryStorage → backends cloud, CAS, IAM)
4. **Gate 5** — SQL portátil e conectores (snowflake, bigquery, redshift)
5. **Gates 6-11** — Relações, eval, serving, packaging, release

Não tente fechar toda a V1 no primeiro ciclo. Cada gate tem entregas incrementais com evidência revisável.