# Semantic Layer for AI Agents — Decisões

> Decisões de design agnósticas de projeto. Legenda de evidência:
> - **[REPRODUZIDO]**: verificado num protótipo, com teste automatizado ou execução real contra um warehouse;
> - **[RACIOCÍNIO]**: derivado do problema, sem medição;
> - **[HIPÓTESE]**: plausível, ainda sem evidência;
> - **[ABERTO]**: decisão ainda não tomada.
>
> As evidências [REPRODUZIDO] vêm de um protótipo anterior. A biblioteca precisa reproduzi-las de novo com os próprios testes e dados sintéticos.

---

## D1 — Schema fora do system prompt; retrieval obrigatório

- **Problema:** o prompt de um agente real já leva instruções, catálogo de skills, histórico e resultados de tools. Injetar o schema de todas as tabelas dilui a atenção do modelo e não escala com o número de tabelas.
- **Opções:** (a) schema no prompt, enxugado; (b) schema no prompt + tool complementar; (c) prompt só com direcionamento + tools de retrieval por referência.
- **Escolha:** (c).
- **Trade-off:** mais tool calls e latência, e perda do cache de prompt nessa parte. Em troca, o contexto fica limpo e escala.
- **Evidência:** [RACIOCÍNIO]. O ganho de qualidade é [HIPÓTESE] até o eval (D13).

## D2 — Allowlist explícita; nada de discovery livre

- **Problema:** um catálogo que descobre objetos sozinho pode ampliar o que o agente acha que pode consultar, e isso vira um problema de permissão.
- **Opções:** (a) scan de databases/schemas; (b) só objetos declarados.
- **Escolha:** (b). Declarar ou alterar um objeto é o gatilho do incremental. O catálogo nunca serve como fonte de autorização.
- **Trade-off:** adicionar uma tabela exige um gesto humano (uma linha de config). É intencional.
- **Evidência:** [REPRODUZIDO] o sync descobriu exatamente os objetos declarados.

## D3 — Não depender de ferramentas de transformação (dbt etc.)

- **Problema:** o manifest de ferramentas como o dbt seria uma ótima fonte de linhagem e descrições, mas nem todo ambiente tem acesso a ele.
- **Escolha:** o núcleo depende só do warehouse (catálogo de colunas, comentários, DDL, perfil semiestruturado e, no futuro, histórico de queries). Um connector de manifest pode existir como fonte **opcional**.
- **Consequência:** sem manifest, o enriquecimento por LLM vira a principal fonte de semântica, e por isso a revisão humana é central.
- **Evidência:** [RACIOCÍNIO].

## D4 — Registry em object storage com ponteiro ativo, não no repositório

- **Problema:** com o catálogo versionado junto do código, instâncias deployadas de versões diferentes do código (ex.: ambientes de teste vindos de branches) leem catálogos diferentes.
- **Opções:** (a) arquivos no repositório/imagem, publicados via PR; (b) object storage com ponteiro ativo.
- **Escolha:** (b), atrás de um protocolo `Storage` (local, GCS, depois S3). Bucket dedicado; o runtime só lê.
- **Trade-off:** a revisão sai do diff de PR e passa a ser feita pela CLI (`inspect`, `overrides pull/push`).
- **Evidência:** [REPRODUZIDO] publish, imutabilidade e rollback com storage em memória. [ABERTO] reproduzir contra o storage real.

## D5 — Storage do catálogo separado de outros artefatos da aplicação

- **Escolha:** configuração própria (bucket/prefixo dedicado). Sem ela, a CLI falha em vez de cair num default.
- **Motivo:** permissões diferentes (runtime só lê, publicador escreve) e nada de misturar com uploads ou logs.
- **Evidência:** [RACIOCÍNIO].

## D6 — `generated` separado de `overrides`, com precedência humana

- **Problema:** a LLM não pode sobrescrever correções humanas em silêncio.
- **Escolha:** dois artefatos. A máquina reescreve só o `generated`. Os overrides também ficam no storage, versionados.
- **Schema que invalida um override:** vira conflito explícito no relatório. O override nunca é apagado.
- **Evidência:** [REPRODUZIDO] a detecção de conflito (objeto inexistente, coluna ausente). [ABERTO] a semântica do merge.

## D7 — Diff por objeto; o que não mudou fica congelado

- **Problema:** recompilar o conjunto inteiro porque entrou um objeto é caro e pode **regenerar** descrições já consolidadas, criando divergência.
- **Escolha:** fingerprint por objeto. Só `added`/`changed` avançam. `unchanged` reaproveita a entrada anterior byte a byte, mesmo se o prompt ou o modelo de compilação mudar. Recompilar só com ordem explícita (`--recompile <key>`).
- **Detalhe:** os metadados de todos os objetos são relidos (barato) para calcular o fingerprint. A LLM (cara) roda só no que mudou.
- **Evidência:** [REPRODUZIDO] com um objeto novo, só ele vira `added` e os demais mantêm o `discovered_at`; sem mudança → `no_changes`.

## D8 — DDL canônico sem comentários; DDL bruto como evidência

- **Problema:** ferramentas de transformação colam comentários com metadados de execução no DDL (versão, target). Com eles no fingerprint, um upgrade da ferramenta marcaria tudo como alterado.
- **Escolha:** canônico via sqlglot com `comments=False`. O DDL original vai para `ddl_raw`, fora do fingerprint, porque os comentários escritos por humanos no SQL costumam documentar grão, chaves e decisões (é evidência valiosa para o enriquecimento).
- **Trade-off aceito:** uma mudança só de comentário não atualiza o `ddl_raw` de um objeto congelado.
- **Evidência:** [REPRODUZIDO] com comentários o fingerprint mudava a cada versão da ferramenta; sem eles ficou estável. O sqlglot parseou as construções típicas de Snowflake (CTE, `* EXCLUDE`, `col:path::type`, `OBJECT_CONSTRUCT`, `NOT EXISTS`).

## D9 — Perfil de colunas semiestruturadas: opt-in, só chaves e tipos, por discriminador

- **Problema:** em tabelas de eventos/alertas, a semântica fica dentro de uma coluna JSON/VARIANT. O catálogo do banco só mostra `PAYLOAD VARIANT`. Sem as chaves internas, as relações com outras tabelas ficam invisíveis.
- **Escolha:** `FLATTEN` agrupado por um discriminador declarado (ex.: `PAYLOAD:type::string`), retornando só nome da chave e tipo. Nunca valores de campo. Opt-in.
- **Evidência:** [REPRODUZIDO] o perfil separou corretamente grupos de chaves por tipo de evento, sem expor valores.
- **Atenção:** o valor do discriminador (ex.: o nome do tipo de evento) aparece no catálogo. É um rótulo, não um dado, mas trate-o como metadado sensível se o seu caso exigir.

## D10 — Relação `forbidden` como cidadã de primeira classe

- **Problema:** parte do conhecimento crítico é negativo ("nunca junte estas duas views: duplica métricas").
- **Escolha:** `RelationshipType.FORBIDDEN` com `reason` obrigatório.
- **Evidência:** [RACIOCÍNIO]. Regras desse tipo são comuns em documentação informal de times de dados.

## D11 — Payload por referência; exceção para analysis patterns

- **Escolha:** as tools devolvem ids, nome da tabela e colunas relevantes, sem conteúdo bruto. Um analysis pattern devolve o trecho do "como fazer" para poupar uma segunda leitura.
- **Evidência:** [ABERTO].

## D12 — A camada de dados é separada da camada de análise

- **Escolha:** a lib cobre só o conhecimento sobre dados. Contexto de negócio livre (calendários, playbooks, contexto de mercado) continua no mecanismo que a aplicação já usa.
- **Motivo:** naturezas diferentes. Uma é estruturada e ligada a objetos físicos; a outra é texto livre do usuário.

## D13 — Eval construído do zero, antes de declarar valor

- **Fato:** **observabilidade** (traces, LLM-judge pontual) não é um **processo de evaluation**. Produto com pouco uso não gera traces suficientes para um baseline.
- **Escolha:** golden set de 20–30 casos escritos por humanos. Primeiro um retrieval eval determinístico (recall/precisão, avisos críticos, tamanho do payload). Depois um A/B end-to-end (schema no prompt × lib), usando o tracing só como instrumento de medida.
- **Casos obrigatórios:** grãos diferentes (realizado diário × meta mensal), objeto novo depois da compilação, pergunta sem resposta.
- **Evidência:** [ABERTO].

## D14 — Dependências mínimas

- **Escolha:** núcleo com `pydantic`, `sqlglot` e `pyyaml`. Connectors e storages como extras (`semantic-layer[snowflake]`, `[gcs]`). CLI em `argparse` ou Typer como extra. LangChain só no adaptador (`[langchain]`).
- **Interface de LLM:** um protocolo mínimo de "geração estruturada". Adaptadores para o modelo que a aplicação já tem.

## D15 — DDL é best-effort

- **Escolha:** falta de privilégio para ler o DDL não derruba o sync. O objeto vai para `ddl_unavailable`.
- **Evidência:** [REPRODUZIDO] em teste. Secure views (ou equivalentes) costumam esconder o DDL de quem não é owner.

---

## Padrões que a lib deve detectar (vistos em ambientes reais, descritos de forma genérica)

| Padrão | Como detectar | Saída esperada |
|---|---|---|
| Views do catálogo lendo a mesma tabela-base em **ambientes diferentes** (dev × prod) | `dependencies` com o mesmo nome em databases distintos | aviso `environment_mismatch` |
| **Vocabulários divergentes** na mesma dimensão (ex.: nomes de marca normalizados de jeitos diferentes) | perfil de valores distintos (opt-in) ou CASE/mapeamentos no DDL | relação `requires_mapping` ou `forbidden` |
| View que é só `select *` de uma tabela-base | DDL canônico trivial | enriquecimento usa colunas e comentários; linhagem aponta para a base |
| Grão e chave documentados em comentários do SQL | `ddl_raw` | evidência para propor o grão |
| Ligação por chave + janela temporal entre eventos e métricas | chaves do perfil semiestruturado + colunas de data/início/fim | relação `temporal` `proposed`, com limitação "associação ≠ causalidade" |

## Decisões em aberto

1. Se a camada gerada fica num arquivo irmão do snapshot estrutural ou no mesmo arquivo.
2. Gatilho de publicação no pipeline (mudança na allowlist? agenda?) e identidade de quem publica.
3. Recarga no runtime: só no boot ou TTL relendo o ponteiro.
4. Busca: textual primeiro; embeddings só com ganho medido.
5. Nome e empacotamento da lib, e quais connectors e storages entram na v0.1.
