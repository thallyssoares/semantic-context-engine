# To-Do — Planejamento da biblioteca Semantic Context Engine

Marque `[x]` somente depois de evidência revisável. Basear decisões de release em `SCE_LIBRARY_RELEASE_GUIDELINES.md`; auditoria atual em `release-diagnostic.md`. Este checklist cobre planejamento e gates; não é autorização para publicar no PyPI.

## MVP inicial autorizado — branch `work/structural-hardening`

- [ ] **Packaging e uso fora do checkout**: TOML parseável; build wheel/sdist; dependências runtime/dev corretas; import público; instalar artefato em venv limpo e executar quickstart.
- [ ] **Source extensível coerente**: protocolo único por chave/FQN; implementação de referência não FakeSource; unknown provider falha; testar allowlist e omissões.
- [ ] **Storage local íntegro**: namespacing uniforme; persistir snapshot imutável antes do active pointer; dry-run sem escrita; publish idempotente; falha mantém ativo.
- [ ] **Vertical estrutural**: API e CLI usam mesmos serviços; relatório/diff, publish e load/inspect demonstrados ponta a ponta.
- [ ] **Docs de adoção**: README/quickstart em inglês, extensão custom Source, limites explícitos (sem conector warehouse nesta fase).
- [ ] **QA e evidência**: comandos limpos de teste/build/smoke; revisão independente; nenhum arquivo de produção, segredo ou licença inventada.
- [ ] **GitHub**: sincronizar somente na branch autorizada; confirmar commit remoto. Não mergear em `main` nem publicar no PyPI.

## Evoluções posteriores ao MVP

- [ ] Enriquecimento LLM, grão, famílias de coluna, fórmulas e proveniência.
- [ ] Relações, cardinalidade/fanout, hierarquias e overrides semânticos.
- [ ] Conectores reais de warehouse, AST SQL seguro, limites de custo e storage cloud.
- [ ] Serving/cache, integrações de framework/MCP e diagnóstico/evals de produto.
- [ ] Otimização, paralelismo ou Rust apenas após profiling de workload real.
- [ ] Gates públicos de release: licença/IP, nome/import e versionamento, CI/security review, wheel/sdist auditados, publicação OIDC com aprovação específica.

## Revisão e decisão arquitetural

- [ ] **Gate 0 — Congelar baseline e decisões abertas**
  - Arquivos de referência: anexos `decisions.md`, `diagnosis.md`, `evaluation.md`, `implementation.md`, `spec.md`; V1 na raiz do repositório.
  - Criar matriz requisito → fonte → evidência → fase → futuro teste.
  - Registrar todas as decisões abertas do PRD, com owner, evidência, alternativa, decisão/defer e gatilho de reabertura.
  - Delimitar escopo V1 e backlog; separar fato de produção de requisito da biblioteca.
  - Mantenedor decide licença/IP, nome de distribuição/import, versionamento e uma vertical mínima de valor (source → compile/publish → load/serve).
  - Verificar histórico real de releases/tags e disponibilidade do nome antes de escolher versão/nome públicos.
  - Review humano aprovado e gates de segurança/privacidade/compatibilidade sem pendência insegura.
  - Saída: PRD, matriz e decision log revisados.

- [ ] **Gate 1 — Aprovar contratos e threat model**
  - Fechar API pública, schemas, Source/Storage/StructuredLLM, statuses/erros e snapshot compatibility.
  - Documentar fluxos sync/publish/rollback/runtime/override e capacidades ausentes.
  - Fechar credenciais, ACL, dados enviados ao LLM, logging e custo.
  - Aprovar dependências core/extras, Python/CI e diagrama da arquitetura.
  - Definir facade de API consumidora, imports suportados, exceções e comportamento no import.
  - Validar metadata TOML, build de wheel/sdist e package discovery sem migrar backend/layout sem razão observável.
  - Saída: ADRs, schemas e threat model aprovados.

- [ ] **Gate 2 — Baseline sintética e eval reproduzível**
  - Criar fixtures fakes para grão, fórmulas, fanout, variantes, linhagem, overrides e falhas.
  - Criar casos/gabaritos sintéticos derivados do evaluation.md, revisados por humano.
  - Definir pocket/core, timeouts, repetições e pareamento.
  - Confirmar que fixtures não carregam dados identificáveis nem valores de produção.
  - Saída: harness repetível e relatório baseline.

## Execução futura (só depois de aprovação dos gates)

- [ ] **Gate 2A — Fechar bloqueadores de adoção**
  - Arquivos: `pyproject.toml`, `semantic_layer/__init__.py`, `semantic_layer/registry.py`, `semantic_layer/config.py`, `semantic_layer/cli.py`, demo/tests.
  - Corrigir o parse TOML e definir metadata/nome/import com decisões do Gate 0.
  - Corrigir ponteiro namespaced e ordem de publish; provar snapshot completo antes do active pointer, isolamento de namespaces e falha/rollback.
  - Corrigir demo que hoje falha em `published_at` e CLI que espera `engine.registry` sem API correspondente.
  - Corrigir asserção dry-run: verificar `active.json` no caminho real do registry (hoje o teste checa `base_dir/demo/active.json`, mas storage lê `base_dir/active.json`).
  - Testar API pública via import e wheel/sdist instalados fora do checkout; quickstart precisa funcionar em venv limpo.
  - Saída: nenhuma falha P0 do `release-diagnostic.md`; QA independente aprova.

- [ ] **Gate 3 — Scaffold e camada estrutural**
  - Implementar modelos, config, FakeSource, MemoryStorage, canonicalização, dependências, fingerprint, diff e sync público.
  - Cobrir critérios 1.1–1.14 do `implementation.md` com asserts nos fluxos públicos.
  - Testar `pytest -q`, dry-run, publish, idempotência, falha sem troca de ativo e rollback.
  - Builder + QA independentes aprovam evidência; um commit por item em branch autorizada.

- [ ] **Gate 4 — Storage**
  - Implementar conformidade local/memory; depois backends cloud aprovados.
  - Testar exclusividade, CAS concorrente, falha injetada, read-only e rollback.
  - Saída: mesma suíte passa para cada backend suportado; IAM anexado.

- [ ] **Gate 5 — SQL e conectores**
  - Implementar AST SQL, fake/DuckDB e conectores na ordem aprovada.
  - Testar capabilities, DDL best-effort, semiestruturado, golden dialect e limites de custo.
  - Provar que consultas de build não retornam linhas cruas.

- [ ] **Gate 6 — Enriquecimento semântico**
  - Implementar protocolo LLM, três etapas, validação de colunas, grão, fórmulas, timeout, retries e bake-off.
  - Provar que saídas inválidas não são servidas/publicadas e overrides de taxa vencem sugestões.

- [ ] **Gate 7 — Relações e hierarquias**
  - Implementar candidatos, normalização, agregados match/cardinality/fanout, linhagem, forbidden e reuse.
  - Provar que proposta LLM não vira relação aceita sem validação e forbidden gera zero consulta.

- [ ] **Gate 8 — Overrides, registry e CLI**
  - Implementar generated/overrides separados, conflito persistente, inspect, review, push e activate.
  - Provar que override conflitante nunca é apagado e rollback só move ponteiro.

- [ ] **Gate 9 — Serving e adapters**
  - Implementar view/cache, índice/detalhe, payload budget e resultado fresh/stale/unavailable.
  - Testar prompt byte a byte com tool desligada e smoke de cada extra aprovado.

- [ ] **Gate 10 — Evaluation/measurement/diagnosis**
  - Rodar pocket/core conforme decisões, comparar casos pareados e relatar excluídos/custos/latência.
  - Calibrar checagens sem gabarito; implementar diagnóstico apenas se escopo aprovado.

- [ ] **Gate 11 — Release candidate**
  - Validar package name, licença, wheel/sdist, instalação limpa, extras, docs e API/snapshot compatibility.
  - Completar security review, QA completa, rollback e plano de rollout gradual.
  - Buildar/inspecionar wheel e sdist; instalá-los em ambientes limpos independentes e rodar quickstart em ambos.
  - Separar CI comum de publisher; OIDC protegido e aprovação do mantenedor para publicar em qualquer índice.

## Backlog explicitamente fora do início do trabalho

- [ ] Não remover schema do prompt sem A/B e flag de rollback.
- [ ] Não fazer publicação automática até identidade, gatilho e auditoria serem decididos.
- [ ] Não adicionar camada de métricas, embeddings ou analysis patterns sem evidência aprovada.
- [ ] Não assumir MCP, multi-namespace ou escopo por agente antes de fechar os gates respectivos.
- [ ] Não adicionar Postgres ou outros conectores relacionais à primeira entrega sem aprovação de prioridade e proteção de carga.
- [ ] Não migrar para `src/`, trocar build backend ou mudar para Rust apenas para alinhar com exemplos; demonstrar custo/benefício primeiro.
- [ ] Não considerar storage cloud, diagnosis, MCP, múltiplos frameworks ou performance extrema precondição automática de 0.1; ligar cada item ao valor mínimo que a vertical escolhida promete.
