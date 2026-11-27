# Semantic Layer for AI Agents — Spec

> Documento de design de uma biblioteca Python independente. Não contém código, schemas, dados ou configurações de nenhum sistema específico. Todos os exemplos são sintéticos.

## 1. Problema

Agentes de IA que analisam dados de um warehouse conseguem gerar SQL válido, mas erram a semântica: escolhem a tabela errada, ignoram a granularidade, multiplicam métricas em joins, calculam média de taxas e não reconhecem quando os dados não respondem a pergunta.

Os jeitos comuns de passar esse conhecimento ao agente não escalam:

| Abordagem comum | Problema |
|---|---|
| Injetar o schema de todas as tabelas no system prompt | O prompt já carrega instruções, skills, histórico e resultados de tools. Somar schemas dilui a atenção do modelo, e o problema cresce a cada tabela nova. |
| Regras em markdown solto ("nunca junte A com B") | Sem estrutura, sem vínculo com o objeto físico, sem detecção quando o schema muda. |
| Semântica embutida em código, prompts ou tools | Cada tabela nova exige um dev mexendo no agente. O conhecimento escrito à mão envelhece. |

## 2. Proposta

Uma biblioteca que separa o **conhecimento sobre os dados** da **implementação do agente**:

1. **compila**, sob demanda (CLI ou pipeline), um catálogo versionado sobre um conjunto **explicitamente autorizado** de tabelas e views;
2. **atualiza** esse catálogo de forma incremental, objeto por objeto;
3. **enriquece** o catálogo com semântica proposta por LLM, sob revisão humana;
4. **serve** ao agente só o recorte necessário, por tools, com payload por id e referência.

**Não é:** chatbot, agente de SQL, executor de consultas, plataforma de analytics, serviço separado, UI administrativa nem banco de grafos obrigatório. Também não substitui o contexto de negócio da camada de análise (calendários, playbooks, contexto de mercado). A lib cobre a **camada de dados**. As duas convivem.

**Princípio:** os agentes descobrem o contexto dos dados, em vez de depender de conhecimento mantido à mão no prompt.

## 3. Arquitetura

```text
BUILD-TIME (CLI / pipeline)                         RUNTIME (aplicação, só leitura)
─────────────────────────────                       ─────────────────────────────
Allowlist de objetos (config do usuário)            carrega o snapshot ativo (ponteiro)
        │                                                   │
        ▼                                                   ▼
Source connector (ex.: Snowflake)                   Retrieval tools (id/referência)
  colunas, tipos, comentários                         filtradas por escopo do agente
  DDL de views                                              │
  perfil de chaves semiestruturadas (opt-in)                ▼
        │                                           o agente planeja e consulta com as
        ▼                                           próprias tools de dados
normalize → ObjectSnapshot + fingerprint
        │
        ▼
diff por objeto vs snapshot ativo
  (iguais = congelados; só novos/alterados avançam)
        │
        ▼
enriquecimento LLM (só novos/alterados) → proposed
        │
        ▼
validação + conflitos com overrides humanos
        │
        ▼
publish (opt-in) → storage: snapshot imutável + ponteiro ativo gravado por último
```

### 3.1 Layout do registry (qualquer object storage ou filesystem)

```text
<root>/<namespace>/active.json                          {"version", "published_at"}
<root>/<namespace>/snapshots/<version>/structural.json  catálogo estrutural (imutável)
<root>/<namespace>/snapshots/<version>/semantic.json    camada gerada (proposed)      [incremento 2+]
<root>/<namespace>/snapshots/<version>/report.json      relatório do sync
<root>/<namespace>/overrides/overrides.yaml             conhecimento humano (nunca sobrescrito pela máquina)
```

- `generated` (máquina) e `overrides` (humano) ficam separados. Na visão final, o humano sempre vence.
- O runtime só lê. A permissão de escrita fica só com quem publica.
- Todas as instâncias da aplicação leem a mesma camada, independente de qual versão do código foi deployada.

## 4. Escopo do primeiro incremento

Compilação **estrutural e determinística**, sem LLM:

- protocolo de `Source` + connector Snowflake (colunas, comentários, DDL tolerante a falta de privilégio, perfil de chaves VARIANT opt-in);
- normalização com DDL canônico (sem formatação e sem comentários) e extração de dependências;
- fingerprint por objeto, diff por objeto, congelamento do que não mudou;
- registry com snapshots imutáveis, ponteiro ativo e rollback, sobre um protocolo de `Storage` (filesystem local e GCS na primeira versão);
- overrides humanos com detecção de conflito;
- CLI `sync | inspect | activate | overrides pull|push`.

## 5. Contrato observável

### 5.1 Configuração

```yaml
# semantic.yaml (versionado; sem credenciais)
namespace: demo
source:
  type: snowflake            # credenciais via env / secret manager
objects:                     # allowlist explícita
  - key: vendas_diarias
    fqn: DEMO.GOLD.VW_VENDAS_DIARIAS
    description: "Vendas por dia, loja e produto"
    hint: "Use para receita e unidades"
  - key: eventos
    fqn: DEMO.GOLD.VW_EVENTOS
    variant_discriminators:
      PAYLOAD: "PAYLOAD:type::string"   # agrupa o perfil de chaves por tipo de evento
storage:
  type: gcs                  # ou: local
  uri: gs://<bucket>/semantic
profiling:
  variants: false            # opt-in
```

A allowlist pode vir de um arquivo ou de um callable da aplicação. É ela que define o que o catálogo enxerga.

### 5.2 API Python (proposta)

```python
from semantic_layer import SemanticEngine

engine = SemanticEngine.from_config("semantic.yaml")
report = engine.sync(publish=False)      # dry-run por padrão
report = engine.sync(publish=True)

view = engine.load_active()              # runtime
ctx = view.search("receita vs meta por região")
tools = view.as_langchain_tools(scope=["vendas_diarias", "metas_mensais", "lojas"])
```

### 5.3 CLI (mesma lógica da API, sem pipeline paralelo)

| Comando | Efeito | Escreve? |
|---|---|---|
| `semantic sync [--profile-variants]` | descobre, compara e imprime o relatório (dry-run) | não |
| `semantic sync --publish` | idem e publica se houver mudança sem falha | sim |
| `semantic inspect [--version V]` | resume o snapshot | não |
| `semantic activate V` | rollback/roll-forward do ponteiro | só o ponteiro |
| `semantic overrides pull` / `push ARQ` | lê / valida e grava os overrides | push sim |

Exit code ≠ 0 quando `status == "failed"`.

### 5.4 Relatório do sync

```json
{
  "status": "dry_run | published | no_changes | failed",
  "baseline": "<versão ativa | null>", "candidate": "<versão nova | null>",
  "added": [], "changed": {"<key>": ["<campos>"]}, "removed": [], "unchanged": [],
  "failed": {"<key>": "<erro>"}, "ddl_unavailable": [],
  "override_conflicts": [{"override_id": "...", "problem": "..."}]
}
```

Garantias:
- falha em qualquer objeto → não publica; o último ativo continua valendo;
- nada mudou e existe ativo → `no_changes`, sem versão nova (idempotência);
- objeto igual → entrada anterior reaproveitada byte a byte;
- o ponteiro é gravado por último; uma versão existente nunca é sobrescrita.

### 5.5 ObjectSnapshot

`key, fqn, object_type, description, hint, table_comment, columns[name,data_type,nullable,comment], ddl_canonical, ddl_raw, ddl_error, dependencies, variant_keys[column,discriminator,key,value_type], fingerprint, discovered_at`.

O **fingerprint** cobre: `fqn, object_type, description, hint, table_comment, columns, ddl_canonical, variant_keys`. Ficam fora: `ddl_raw`, `ddl_error`, `dependencies` (derivado), `discovered_at`.

### 5.6 Contrato semântico (incrementos 2–4)

| Tipo | Campos principais |
|---|---|
| Entity | id, descrição, sinônimos, fonte física, colunas relevantes, **grão**, papel das colunas, status, proveniência |
| Relationship | origem, destino, colunas/expressão, tipo `join \| temporal \| lineage \| forbidden`, **cardinalidade**, **fanout_risk**, restrições, status |
| Metric | nome, expressão, entidade, filtros obrigatórios, dimensões permitidas, grão, **agregação** (`additive \| ratio_of_sums \| non_additive`) |
| Analysis Pattern | intenção, entidades, métricas, estratégia temporal, pré-requisitos, riscos, limitações |
| Provenance | origem, `observed \| proposed \| verified \| rejected \| deprecated`, evidências, modelo e versão do prompt, datas |

### 5.7 Tools de runtime

| Tool | Devolve |
|---|---|
| `search_semantic_context(q)` | ids de entidades, relações e patterns, com o motivo do match |
| `describe_entity(id)` | fqn, grão, colunas relevantes (paginado), métricas, avisos |
| `get_relationships(id)` | relações com cardinalidade, risco e restrições |
| `explain_metric(id)` | regra de cálculo, filtros, agregação |
| `check_answerability(q)` | cobertura disponível + limitações (não promete a resposta) |

Payload por **referência** (ids, nome da tabela, colunas relevantes), nunca conteúdo bruto. Exceção: um analysis pattern devolve o trecho do "como fazer".

O system prompt da aplicação deixa de listar tabelas e passa a ter só o direcionamento: "para qualquer dado, comece por `search_semantic_context`".

## 6. Exemplo sintético completo

### 6.1 Definição

```sql
-- DEMO.GOLD.VW_VENDAS_DIARIAS(DATA DATE, LOJA_ID VARCHAR, PRODUTO_ID VARCHAR, RECEITA NUMBER, UNIDADES NUMBER)
create view VW_VENDAS_DIARIAS as select * from DEMO.SILVER.VENDAS
/* {"app":"dbt","dbt_version":"1.11.2"} */;
-- DEMO.GOLD.VW_LOJAS(LOJA_ID VARCHAR, REGIAO VARCHAR)
```

Allowlist: `vendas_diarias`, `lojas`.

### 6.2 Primeira execução: `semantic sync --publish`

```json
{"status": "published", "baseline": null, "candidate": "20261201T090000Z",
 "added": ["lojas", "vendas_diarias"], "changed": {}, "removed": [], "unchanged": [],
 "failed": {}, "ddl_unavailable": [], "override_conflicts": []}
```

```json
"vendas_diarias": {
  "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS", "object_type": "VIEW",
  "ddl_canonical": "CREATE VIEW VW_VENDAS_DIARIAS AS SELECT * FROM DEMO.SILVER.VENDAS",
  "ddl_raw": "create view ... /* {\"app\":\"dbt\",\"dbt_version\":\"1.11.2\"} */;",
  "dependencies": ["DEMO.SILVER.VENDAS"], "fingerprint": "9f2c…",
  "discovered_at": "2026-12-01T09:00:00+00:00"
}
```

### 6.3 Override humano

```yaml
relationships:
  - id: vendas_lojas
    type: join
    source: vendas_diarias
    target: lojas
    source_columns: [LOJA_ID]
    target_columns: [LOJA_ID]
    reason: "N:1; LOJAS tem 1 linha por LOJA_ID."
```

### 6.4 Upgrade de ferramenta altera só o comentário do DDL → `sync`

```json
{"status": "no_changes", "unchanged": ["lojas", "vendas_diarias"]}
```

### 6.5 Entra `metas_mensais` (grão mês × loja) → `sync --publish`

```json
{"status": "published", "added": ["metas_mensais"], "unchanged": ["lojas", "vendas_diarias"]}
```

`vendas_diarias` e `lojas` mantêm o `discovered_at` original: não foram reprocessados.

### 6.6 `LOJA_ID` renomeada em `VW_LOJAS` → `sync`

```json
{"status": "dry_run", "changed": {"lojas": ["columns", "ddl_canonical"]},
 "override_conflicts": [{"override_id": "vendas_lojas", "problem": "colunas ausentes em lojas: ['LOJA_ID']"}]}
```

O override não é apagado. Ele fica como conflito para revisão humana.

### 6.7 Consulta (runtime)

`search_semantic_context("receita de dezembro vs meta por região")`:

```json
{
  "entities": [
    {"id": "vendas_diarias", "grain": "dia × loja × produto", "why": "receita"},
    {"id": "metas_mensais",  "grain": "mês × loja",           "why": "meta"},
    {"id": "lojas",          "grain": "1 por loja",            "why": "região"}
  ],
  "relationships": [
    {"id": "vendas_lojas", "type": "join", "cardinality": "N:1", "fanout_risk": "none"},
    {"id": "metas_lojas",  "type": "join", "cardinality": "N:1", "fanout_risk": "none"},
    {"id": "vendas_metas", "type": "join", "cardinality": "N:N", "fanout_risk": "high"}
  ],
  "warnings": [
    "Grãos diferentes: agregue vendas a mês × loja ANTES de juntar com metas; o join direto repete a meta em cada dia.",
    "Some a receita e a meta por loja, e só depois agregue por região."
  ]
}
```

O agente usa isso para planejar e só então chama a própria tool de consulta.
