# Semantic Layer for AI Agents — Implementação

> Incrementos pequenos e testáveis para uma biblioteca independente. Todos os testes usam dados sintéticos e fakes. Status: ⬜ não iniciado.

## Estrutura alvo do pacote

```text
semantic_layer/
  models.py            # contrato (Pydantic)
  config.py            # semantic.yaml → allowlist, source, storage
  sources/
    base.py            # protocolo Source
    snowflake.py       # extra [snowflake]
    fake.py            # para testes e exemplos
  normalization.py     # DDL canônico, dependências, fingerprint
  diff.py
  storage/
    base.py            # protocolo Storage
    local.py
    gcs.py             # extra [gcs]
  registry.py          # snapshots, ponteiro, overrides
  overrides.py
  sync.py
  llm/                 # incremento 2
  validation/          # incremento 3
  retrieval/           # incremento 5
  integrations/langchain.py
  cli.py
tests/
examples/demo/         # warehouse fake + semantic.yaml sintético
```

---

## Incremento 1 — Compilação estrutural determinística

### Comportamento
Ler a allowlist, descrever cada objeto pela `Source`, normalizar, calcular o fingerprint, comparar com o ativo, congelar os iguais, gerar o relatório e publicar só com `publish=True`.

### Critérios de aceite

| # | Entrada | Esperado | Motivo |
|---|---|---|---|
| 1.1 | primeiro sync, sem ativo, `publish=False` | `dry_run`, tudo em `added`, nenhum ponteiro criado | dry-run é o padrão |
| 1.2 | dois syncs seguidos sobre o mesmo estado, com publish | 2º = `no_changes`, ativo continua o 1º | idempotência |
| 1.3 | objeto novo após publicar `{a,b}` | `added=[novo]`, `a`/`b` com o `discovered_at` original | diff por objeto (D7) |
| 1.4 | objeto inexistente/sem permissão | `failed`, não publica, ativo intacto | não trocar o válido pelo incompleto |
| 1.5 | leitura de DDL negada | `ddl_unavailable`, sync segue | D15 |
| 1.6 | DDL igual exceto o comentário de ferramenta | fingerprint igual | D8 |
| 1.7 | DDL com CTE, `* EXCLUDE`, `col:path::type`, `OBJECT_CONSTRUCT`, `NOT EXISTS` | parseia; deps sem CTE, sem a própria view e sem duplicata | sintaxe real |
| 1.8 | DDL que não parseia | canônico = whitespace normalizado, deps vazias | degradação graciosa |
| 1.9 | coluna VARIANT com discriminador, `profile_variants=True` | chaves agrupadas por discriminador; nenhuma query lê valores de campo | D9 |
| 1.10 | publish de uma versão existente | `FileExistsError`, ponteiro não muda | imutabilidade |
| 1.11 | `activate v1` depois de v2 / versão inexistente | ativo = v1 / erro | rollback |
| 1.12 | override com tipo inválido | `ValidationError`, nada gravado | validar antes de gravar |
| 1.13 | override para coluna removida | `override_conflicts`, override mantido | D6 |
| 1.14 | config sem storage dedicado | erro claro | D5 |
| 1.15 | mesmas entradas em `LocalStorage` e `GCSStorage` (emulado) | mesmo comportamento | protocolo de storage |

---

## Incremento 2 — Enriquecimento por objeto (LLM)

### Comportamento
Para cada objeto `added`/`changed`, chamar o protocolo `StructuredLLM` com contexto **só daquele objeto** (colunas, comentários, `ddl_raw`, chaves semiestruturadas, descrição e hint). A saída vai para a camada gerada com status `proposed` e proveniência (modelo, versão do prompt, data).

Gera: descrição, sinônimos, **grão** (as colunas que formam a chave do grão), papel de cada coluna (`dimension | additive_measure | non_additive_measure | date | id`) e limitações.

### Critérios de aceite

| # | Entrada | Esperado | Motivo |
|---|---|---|---|
| 2.1 | 1 objeto novo + 7 iguais | exatamente 1 chamada de LLM | custo e não-divergência |
| 2.2 | saída citando coluna inexistente | descartada, `enrichment_failed`, objeto não publicado | a LLM não é verdade |
| 2.3 | DDL com comentário "grão diário por data, loja" | grão proposto `[DATA, LOJA_ID]` com evidência apontando o comentário | usar `ddl_raw` |
| 2.4 | coluna `CTR`/`TAXA_*` | `non_additive_measure`, `recompute_from` quando inferível | não tirar média de taxas |
| 2.5 | segunda execução sem mudança | zero chamadas | congelamento |
| 2.6 | override humano define o grão | a visão final usa o override | precedência humana |
| 2.7 | erro/timeout do provider | retry limitado e depois `enrichment_failed`, sem derrubar o resto | falha parcial clara |
| 2.8 | LLM fake determinística | camada gerada idêntica entre execuções | reprodutibilidade em teste |

---

## Incremento 3 — Enriquecimento relacional + validação de joins

### Comportamento
Para cada objeto novo, propor relações com o catálogo: `join`, `temporal`, `lineage` (das dependências). Validar no warehouse **só com agregações**, sem trazer linhas:
- existência e compatibilidade de tipos;
- **cardinalidade**: `COUNT(*)` vs `COUNT(DISTINCT chave)` em cada lado;
- **fan-out**: `SUM(medida)` antes vs depois do join.

### Critérios de aceite

| # | Entrada | Esperado | Motivo |
|---|---|---|---|
| 3.1 | vendas (dia×loja×produto) → lojas (1 por loja) | `N:1`, `fanout_risk: none` | lado 1 único na chave |
| 3.2 | vendas diárias → metas mensais por loja | `N:N` no grão, `fanout_risk: high`, regra "agregar a mês×loja antes" | meta repetida a cada dia |
| 3.3 | proposta que contradiz um override `forbidden` | rejeitada | humano vence |
| 3.4 | eventos (chave + início/fim) → métricas diárias | `temporal` `proposed` com a janela, limitação "associação ≠ causalidade" | não inferir causa |
| 3.5 | mesma dimensão com vocabulários diferentes nos dois lados | `requires_mapping` | perda silenciosa de linhas |
| 3.6 | relação cujas colunas somem num sync | `pending_review`, não apagada | preservar conhecimento |
| 3.7 | `SUM(medida)` muda após o join | `fanout_risk: high` com os números como evidência | evidência, não intuição |
| 3.8 | duas views dependendo da mesma base em databases de ambientes diferentes | aviso `environment_mismatch` | padrão comum |
| 3.9 | validação sem permissão de execução | relação fica `proposed` sem cardinalidade medida, com motivo | validação é opt-in |

---

## Incremento 4 — Métricas e analysis patterns

### Comportamento
- **Metric**: expressão, entidade, filtros obrigatórios, dimensões permitidas, grão, agregação. Métricas podem vir de overrides (humano) ou ser propostas.
- **Analysis Pattern** (YAML): intenção, entidades, métricas, estratégia temporal, pré-requisitos, riscos, limitações. Os propostos nunca são certificados automaticamente.

### Critérios de aceite

| # | Entrada | Esperado | Motivo |
|---|---|---|---|
| 4.1 | métrica `ctr` | `SUM(clicks)/SUM(impressions)`, `aggregation: ratio_of_sums` | nunca a média de taxas |
| 4.2 | métrica referindo coluna inexistente | `ValidationError` no push | integridade |
| 4.3 | métrica com filtro obrigatório (ex.: só registros ativos) | o filtro aparece em `explain_metric` | evitar contagem errada |
| 4.4 | pattern "realizado vs meta" | agregação ao grão da meta antes do join + filtro de versão vigente da meta | caso clássico de fan-out |
| 4.5 | pattern "impacto de indisponibilidade em campanha" | janela temporal + limitação causal explícita | associação ≠ causalidade |

---

## Incremento 5 — Runtime: carga + tools de retrieval

### Comportamento
- `load_active()`: lê o ponteiro, o snapshot e os overrides e monta a visão final em memória. Se o storage falhar, devolve uma visão vazia com status explícito, sem quebrar a aplicação.
- Tools: `search_semantic_context`, `describe_entity`, `get_relationships`, `explain_metric`, `check_answerability`, com filtro de **escopo** por agente.
- Busca textual (nomes, descrições, sinônimos) + expansão de 1 salto pelas relações.
- Adaptador LangChain/LangGraph em `integrations/`.

### Critérios de aceite

| # | Entrada | Esperado | Motivo |
|---|---|---|---|
| 5.1 | agente com escopo `[A,B]` pergunta sobre C | C não aparece | escopo |
| 5.2 | `describe_entity` de um objeto com 200 colunas | só as colunas relevantes + cursor | economia de contexto |
| 5.3 | pergunta "receita vs meta por região" no demo | `vendas_diarias`, `metas_mensais`, `lojas` + aviso de fan-out | caso canônico |
| 5.4 | pergunta sem cobertura | `check_answerability` → `covered: false` + motivo | reconhecer limitação |
| 5.5 | storage indisponível | visão vazia + status; tools respondem "catálogo indisponível" | resiliência |
| 5.6 | payload de `search` | só ids e referências; tamanho limitado por config | D11 |

---

## Incremento 6 — Guia de integração (prompt e flag)

### Comportamento
Documentar e oferecer um helper com o trecho de system prompt de direcionamento ("comece por `search_semantic_context`") e um padrão de feature flag para o A/B (schema no prompt × lib).

| # | Entrada | Esperado |
|---|---|---|
| 6.1 | flag desligada no exemplo | prompt com o schema (baseline) |
| 6.2 | flag ligada | sem schema; só o direcionamento |
| 6.3 | objeto novo sincronizado | o agente do exemplo o encontra sem editar o prompt |

---

## Incremento 7 — Eval

### Comportamento
- `evaluation/cases.yaml` sintético: 20–30 casos com as entidades, relações, métricas e avisos esperados.
- Cobertura: 1 tabela; várias tabelas; filtro obrigatório; relação ambígua; grãos diferentes; associação temporal; pergunta sem resposta; objeto novo depois da compilação.
- `semantic evaluate --baseline V1 --candidate V2` → relatório comparável.

| # | Entrada | Esperado |
|---|---|---|
| 7.1 | dois snapshots | relatório com regressões e recomendação (`PASS \| REVIEW \| FAIL`) |
| 7.2 | caso "meta mensal × realizado diário" | o aviso de fan-out é obrigatório; ausência = falha |
| 7.3 | resultado neutro/negativo | registrado (não é motivo para esconder) |

---

## Primeira tarefa que o Builder pode executar

**Scaffold + contrato + diff, sem nenhum warehouse real.**

1. Criar o repositório do pacote `semantic_layer` com `pyproject.toml` (deps do núcleo: `pydantic`, `sqlglot`, `pyyaml`; dev: `pytest`).
2. Implementar `models.py` com `ColumnMeta`, `VariantKey`, `ObjectSnapshot`, `StructuralSnapshot`, `ReviewStatus`, `RelationshipType` (incluindo `forbidden`), `RelationshipOverride`, `Overrides`.
3. Implementar `sources/base.py` (protocolo `Source.describe(fqn, variant_discriminators) -> RawObjectMetadata`) e `sources/fake.py`, que lê um warehouse sintético de um dict/YAML (os objetos do exemplo da spec: `VW_VENDAS_DIARIAS`, `VW_LOJAS`, `VW_METAS_MENSAIS`).
4. Implementar `normalization.py` (canônico com `comments=False`, dependências sem CTE nem a própria view, fingerprint com os campos da spec §5.5) e `diff.py`.
5. Testes: casos 1.3, 1.6, 1.7 e 1.8 deste documento, usando só a `FakeSource`.
6. Critério de pronto: `pytest -q` verde e um `examples/demo/run_diff.py` que imprime o diff entre "antes" e "depois de adicionar `metas_mensais`".

Depois: storage local + registry (casos 1.1, 1.2, 1.10–1.13) e, em seguida, o connector Snowflake.
