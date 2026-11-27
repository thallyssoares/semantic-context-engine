# PRD — Semantic Context Engine como biblioteca

**Status:** execução do MVP inicial no GitHub autorizada pelo mantenedor em 2026-11-27; isso não autoriza merge na `main`, publicação no PyPI ou definição de licença.
**Produto:** biblioteca Python independente para compilar, versionar e servir contexto semântico confiável de dados analíticos para agentes.
**Base de evidência:** decisões, especificação, implementação, diagnóstico, avaliação e protótipo de produção anexados pelo usuário. Números de produção são evidência do sistema de origem, não promessa de resultado da biblioteca.
**Diretriz de release:** `SCE_LIBRARY_RELEASE_GUIDELINES.md` v1.0, lido integralmente em 2026-11-27. Esse guia é referência permanente para decisões futuras, junto dos requisitos funcionais e decisões da SCE.

## 1. Resumo executivo

A SCE transforma metadados e evidências agregadas de fontes analíticas em um catálogo versionado que orienta agentes sobre significado, grão, medidas, relações seguras e ressalvas. A biblioteca deve extrair a arquitetura vencedora do protótipo que operou em produção, desacoplando-a da aplicação original sem perder as proteções que foram aprendidas por testes, falhas e uso real.

O produto separa publicação e runtime. Um processo autorizado compila e publica snapshots imutáveis; consumidores de runtime leem o ponteiro ativo e não precisam de permissão de escrita nem de conexão de compilação. A descoberta é limitada por allowlist explícita. O catálogo é evidência e orientação; não concede autorização para consultar dados.

O primeiro incremento existente neste repositório é apenas o início da camada estrutural. Ele prova alguns fluxos básicos de sync, diff e allowlist sobre FakeSource e storage local. Não constitui a implementação completa da V1 definida nos anexos: faltam contratos finais, storage com garantias, fontes, enriquecimento, relações, serving, integrações, diagnóstico e eval. A documentação deve evitar sugerir paridade com o sistema de produção.

O diagnóstico de release mostra que o estado local ainda não é empacotável: `pyproject.toml` falha no parse TOML; o símbolo `SemanticEngine` não está exportado no pacote raiz; o exemplo de diff falha ao publicar; e a asserção de dry-run atual verifica um path diferente daquele lido pelo registry. A primeira release deve partir de um vertical slice funcional testado após instalar wheel/sdist, não de uma tentativa de empacotar toda a arquitetura nem de publicar apenas o scaffold.

### Corte do MVP inicial no GitHub

O MVP desta etapa é uma biblioteca estrutural utilizável por um desenvolvedor que implemente/adapte uma `Source`: configurar uma allowlist, ler metadados, normalizar e comparar snapshots, executar dry-run, publicar explicitamente em storage local namespaced, carregar o snapshot e inspecionar o resultado pela API pública. O caminho deve funcionar a partir de uma instalação construída, fora do checkout. Um adapter falso é apenas fixture/demo; a documentação deve declarar que nenhum conector de warehouse é incluído nesta fatia. A fonte extensível tem de ser um contrato público coerente e exercitado com uma implementação controlada não baseada em FakeSource.

O MVP não promete a SCE completa de produção nem constitui release pública. Enriquecimento LLM, fórmula confiável, relações validadas, backends cloud, overrides avançados, runtime/adapters de framework, diagnóstico, métricas, performance/Rust e publicação no PyPI são evoluções ou gates posteriores. Antes de release pública ainda são obrigatórios, entre outros, decisão de licença/IP, nome/import/distribuição, compatibilidade de snapshots, revisão de segurança, CI e release engineering protegido.

## 2. Problema e oportunidade

Agentes de dados precisam saber qual objeto responde uma pergunta, qual é seu grão, quais colunas são medidas aditivas ou taxas, que fórmulas devem ser recalculadas, quais relações multiplicam linhas e quais limitações precisam ser comunicadas. Inserir todo o schema no prompt não escala e compete com outras instruções; pedir ao LLM que invente relações produz plausibilidade sem evidência.

O protótipo de produção já consolidou uma abordagem: catálogo recuperável por tool, sem discovery livre; metadados e dados agregados como evidência; LLM como proponente/anotador; código como validador; overrides humanos com precedência; e eval pareado para medir valor. A oportunidade é tornar essa abordagem reutilizável, instalável, testável e independente da aplicação original.

## 3. Visão, usuários e tarefas

### Visão

Uma aplicação instala a SCE, configura fontes, storage e objetos autorizados, compila um catálogo revisável e oferece a agentes uma interface pequena e previsível para buscar índice e detalhes semânticos.

### Usuários principais

- **Arquiteto/administrador de dados:** define allowlist, políticas de custo, storage, publicação e permissões.
- **Curador de catálogo:** revisa inferências, mantém overrides e resolve conflitos após mudanças de schema.
- **Desenvolvedor de aplicação/agente:** integra uma função de retrieval ou adaptador e registra a versão do catálogo usada.
- **Agente analítico:** consulta índice/detalhes e recebe relações e ressalvas relevantes para formular SQL.

### Jornadas essenciais

1. Instalar o extra correto, validar configuração sem expor credenciais e executar `sync` estrutural em dry-run.
2. Revisar o relatório, enriquecer objetos alterados e publicar atomicamente um snapshot.
3. Consumir o snapshot com acesso de leitura, via API Python independente de framework.
4. Inspecionar, revisar e enviar overrides humanos; resolver conflito sem apagar conhecimento humano.
5. Integrar tool/instruction block gradualmente e medir resultados com eval pareado.
6. Diagnosticar variações apenas quando os dados, limites e integração necessários estiverem configurados.

## 4. Objetivos e métricas de sucesso

### Objetivos do produto

- Preservar comportamento e proteções que foram validados no protótipo de produção.
- Oferecer núcleo pequeno, contratos versionados e extensões opcionais por fonte, storage e integração.
- Tornar falhas, custos, proveniência e estado de publicação observáveis.
- Permitir adoção incremental: estrutural primeiro; semântica e relações depois; integração e avaliação com flags.
- Permitir a uma equipe validar a biblioteca com fakes e dados sintéticos sem credenciais ou dados de clientes.

### Critérios de sucesso para V1 (alvos a ratificar no Gate 0)

- Suíte determinística de contratos passa em todas as combinações suportadas de Source e Storage.
- Snapshot incompleto, falha parcial, conflito de concorrência ou conflito de override nunca substitui o ativo válido.
- Nenhuma consulta gerada de compilação retorna linhas cruas; limites de custo são aplicados antes da execução quando a fonte oferece estimativa.
- Entidades e relações servidas apontam para colunas existentes; relações propostas por LLM não são aprovadas sem validação determinística.
- Reexecução sem mudança não aciona LLM nem publica novo snapshot; objetos e pares inalterados são reutilizados segundo fingerprint/versão de compilação aprovado.
- Runtime não propaga indisponibilidade do catálogo como exceção não tratada ao agente e identifica quando serve cache antigo.
- Evals pocket/core são reproduzíveis, pareados por caso, e reportam infraestrutura separada da pontuação.
- Pacote é instalável em ambiente limpo com dependências mínimas, extras documentados e API pública coberta por testes de compatibilidade.

Não se declara ganho de qualidade, redução de tokens ou latência para novos consumidores antes de reprodução em evals da biblioteca e experimento controlado na aplicação adotante.

## 5. Não objetivos da V1

- Substituir autorização, governança ou ACL do warehouse; allowlist não é controle de acesso.
- Gerar ou executar SQL analítico final do usuário como agente autônomo.
- Tornar dbt ou outro framework de transformação obrigatório.
- Incluir conhecimento geral de negócio que não deriva do catálogo de dados.
- Indexação vetorial/embeddings sem evidência de necessidade e ganho.
- Camada geral de métricas/analysis patterns antes de necessidade demonstrada.
- Auto-publicação sem identidade, política e gatilho aprovados.
- Suporte inicial a todos os bancos, clouds, agentes ou frameworks.
- Usar dados, traces, prompts ou nomes de produção do projeto de origem nos fixtures públicos.

## 6. Princípios e decisões arquiteturais de base

1. **Allowlist explícita:** só objetos declarados entram no catálogo; nunca discovery livre como autorização.
2. **Catálogo fora do prompt:** retrieval é o destino; migração deve ser flagged e avaliada A/B.
3. **Evidência antes de inferência:** código mede/valida; LLM propõe/anota; humano corrige.
4. **Snapshots imutáveis:** `generated` e `overrides` separados; ponteiro ativo atualizado por último e com compare-and-swap.
5. **Incrementalidade:** fingerprints por objeto; inalterados preservados; relações de pares inalterados reutilizadas.
6. **Privacidade por padrão:** consultas agregadas, sem linhas cruas; profiling semiestruturado opt-in e somente chaves/tipos; credenciais fora do YAML.
7. **Degradação explícita:** DDL/capabilities ausentes e runtime indisponível viram estados e ressalvas explícitos, nunca silêncio enganoso.
8. **Framework agnóstico:** API pura primeiro; adaptadores finos opcionais.
9. **Mensuração honesta:** critérios determinísticos separados de juiz LLM; comparação pareada; falhas de infraestrutura fora da nota.
10. **Simplicidade com gates:** não promover componentes opcionais ao núcleo sem benefício medido.

### Arquitetura lógica

- **Configuração:** namespace, allowlist, source, storage dedicado, limites, perfil opcional, LLM e flags.
- **Source:** protocolo de descrição e execução read-only agregada, dialect e capabilities explícitas.
- **Compilador:** camada estrutural → semântica por objeto → relações/hierarquias; consultas SQL construídas como árvore e renderizadas por dialeto.
- **Registry:** snapshots estruturais e semânticos imutáveis, relatório, overrides separados e ponteiro ativo.
- **Serving:** view imutável/cacheada, índice e detalhe, tool pura e bloco de instrução curto.
- **Adapters:** integrações opcionais com frameworks, MCP e provedores LLM; sem dependência obrigatória deles.
- **Operação:** CLI chama os mesmos serviços da API; avaliação, medição e diagnóstico são módulos com dependências e gates próprios.

## 7. Contratos funcionais

### 7.1 Compilação e publicação

- `sync` é dry-run por padrão; publicação exige opção explícita.
- Relatório identifica baseline/candidate, added/changed/removed/unchanged, falhas, DDL indisponível, conflitos de override, enriquecimento e relação.
- Qualquer falha que comprometa completude/consistência bloqueia publish; ativo anterior permanece disponível.
- Nenhuma mudança com ativo presente resulta em `no_changes` sem snapshot novo.
- Snapshot usa namespace e layout documentados; storage dedicado é obrigatório, sem default implícito.
- Rollback/roll-forward move somente o ponteiro para snapshot validado.

### 7.2 Camada estrutural

Registra FQN, tipo, descrição/hints/comentários, colunas, DDL canônico/bruto/erro, dependências, chaves semiestruturadas e constraints declaradas. DDL bruto e erros de obtenção não contaminam fingerprint quando a decisão D8 assim estabelece. Mudanças relevantes produzem lista de campos específica no diff; mudanças de parser/canonicalização exigem testes de estabilidade.

### 7.3 Enriquecimento semântico

Três etapas independentes por objeto alterado: taxonomia, famílias/roles de colunas e síntese de grão/limitações/fórmulas. Toda referência a coluna valida contra schema. Uma única correção de grão usa contagens como evidência; depois disso registra failed em vez de insistir. Saídas têm proveniência e status; erro/timeout limitado não gera conteúdo inventado nem publica entidade inválida.

### 7.4 Relações

Código gera candidatos determinísticos a partir de nomes, chaves semiestruturadas, constraints e linhagem. Validação usa agregados para match por lado, cardinalidade e fanout. LLM pode anotar candidatos validados e propor novos candidatos, sempre sujeitos à mesma validação. Relação `forbidden` é first-class e exige motivo; não é calculada. Match baixo, permissão ausente e risco N:N têm vereditos distintos e não servíveis conforme política aprovada.

### 7.5 Serving e integração

Uma API pura fornece índice sem argumentos e detalhe limitado (até 3 objetos; limite final ratificado no Gate 0). Detalhe completo para objetos solicitados; relações compactas para não solicitados; descrições extensas sob demanda. Falha de storage retorna resultado indisponível ou cache antigo com estado explícito. Adaptadores são extras. Instruction block só é anexado quando a tool está ativa e deve ser testado byte-a-byte quando desativado.

### 7.6 Override humano

Merge humano vence inferências nos campos definidos. Push valida schema e referências; override inválido não é gravado. Alteração de schema que invalida override cria conflito para revisão sem remover o override. Campos de fórmula de taxa precisam cobrir todos os fatores que mudam uma conta e devem ser testáveis contra casos de eval.

## 8. Requisitos não funcionais

- **Segurança:** credenciais apenas via cadeia padrão de ambiente/secret manager; runtime read-only; publicador com escopo mínimo; allowlist nunca substitui ACL; logs sem SQL de valores/dados sensíveis por padrão.
- **Privacidade:** sem linhas cruas; perfil de valores e semiestruturado desligados por padrão; política para discriminadores/amostras deve ser fechada antes de LLM em produção.
- **Integridade:** escrita exclusiva de snapshot, CAS do ponteiro, ponteiro por último, rollback e idempotência testados sob concorrência e falha injetada.
- **Custo:** teto de consultas por objeto/par/diagnóstico; BigQuery dry-run e teto bytes obrigatórios; source capability declara estimativa/amostragem; orçamento encerrado gera resultado parcial com ressalva.
- **Confiabilidade:** falha isolada é reportada por objeto; não troca catálogo ativo por candidato incompleto; runtime tolera catálogo indisponível com fallback observável.
- **Portabilidade:** AST SQL via sqlglot; testes golden por dialeto para funções sensíveis; conformidade comum para todos os conectores e backends.
- **Desempenho:** metas numéricas serão fixadas após benchmark sintético representativo e bake-off; conservar medições originais como referência, não SLA.
- **Manutenibilidade:** versão de schema, prompt, modelo, parser, connector e catálogo registrada; migrações explicitamente testadas.

## 9. Dados, modelo e versionamento

Modelo mínimo contempla `ObjectSnapshot`, `EntitySemantic`, `Relationship`, hierarquias/discriminadores, `Override`, capacidades e relatórios. Contratos completos são os de `spec.md` §6.5, sujeitos à revisão dos open decisions. Fingerprint precisa separar identidade/semântica estável de artefatos voláteis. Cada publicação registra versões de schema de catálogo, compiler, normalizador, prompt e modelo usado. Política de compatibilidade/migração de snapshot é um gate obrigatório antes de storage remoto.

## 10. Fases e gates de produto

As fases abaixo são uma sequência de dependências, não autorização para executar toda a arquitetura sem revisões. Critérios detalhados e itens executáveis estão em `plan.md`, `todo.md` e `release-diagnostic.md`. O roadmap separa bloqueadores do primeiro release público de extensões pós-0.1; não assume que todos os incrementos da arquitetura de produção precisam existir antes do PyPI.

0. **Gate arquitetural e baselining:** fechar oito decisões abertas; reconciliar documentos e contratos; definir pacote, compatibilidade, fontes/storage v1 e threat/cost model.
1. **Reprodutibilidade e contratos:** scaffold limpo, modelos, fakes, conformance harness, casos sintéticos e APIs estáveis.
2. **Camada estrutural robusta:** port da V1 atual para contratos aprovados, parser/fingerprint/diff, dry-run, falhas e relatório; storage memory/local com invariantes.
3. **Storage de produção:** GCS/S3 (ou ordem ratificada), CAS, concorrência, IAM read-only e falha injetada.
4. **Sources e SQL portátil:** Fake/DuckDB conformes; depois Snowflake, BigQuery e Redshift na ordem aprovada; DB-API e capacidades.
5. **Enriquecimento semântico:** LLM protocol, prompts em etapas, validação de coluna, grão, taxas, timeout/custo e bake-off.
6. **Relações e hierarquias:** candidatos, normalização, métricas, fanout, linhagem, forbidden, reuse e validação.
7. **Overrides, registry e publicação:** merge, conflitos, CLI de revisão, activate/rollback e permissões separadas.
8. **Serving e integrações:** API/tool pura, cache/fallback, payload budget, instruction block e adapters opcionais.
9. **Eval, medição e release candidate:** pocket/core, comparação pareada, checagens sem gabarito, packaging, docs, compatibilidade e security review.
10. **Diagnóstico opcional:** implementar somente após pré-requisitos e aceite de custo/privacidade; manter extra isolado.
11. **Fontes relacionais pós-V1:** Postgres/DB-API relacional com réplica read-only, timeout e estatísticas; outros conectores por demanda medida.

### Prioridade de release após diagnóstico

1. Fechar escopo de valor mínimo, import/API público, nome e versão da distribuição, licença e autorização de IP.
2. Corrigir/testar integridade do snapshot e ponteiro ativo, além do demo/quickstart.
3. Validar `pyproject.toml`, backend de build atual, dependências/extras, wheel/sdist e instalação limpa sem renomear/migrar estrutura por preferência.
4. Entregar uma integração vertical de valor (source → compile/publish → load/serve) com ao menos um backend real escolhido pelo mantenedor; FakeSource continua para demo/testes e provider desconhecido deve falhar explicitamente.
5. CI, documentação em inglês, instalação de artefatos e release workflow protegido; publicação somente após autorização específica.
6. Conectores/adapters/diagnóstico/eval avançados ficam pós-0.1 quando não forem necessários à vertical escolhida. Segurança, contratos e testes críticos da vertical escolhida não podem ser adiados.

O estado atual não atende esses pontos P0. Evidências e comandos estão em `release-diagnostic.md`; esta prioridade não aprova decisões de licença, API final, integração ou lançamento.

Cada fase termina com evidência revisável, suite aplicável, revisão arquitetural e revisão independente QA. Bloqueios reabrem o item; não se avança com “passou” sem assertivas que cobrem o comportamento público.

## 11. Open decisions e gates obrigatórios

Os anexos deixam em aberto e o plano não decide unilateralmente:

1. remover o schema do prompt: qual baseline, critério A/B e flag de rollback;
2. gatilho de publicação, identidade de quem publica e separação de credenciais;
3. necessidade de camada de métricas/analysis patterns;
4. busca textual quando catálogo exceder ~50 objetos e condições para embeddings;
5. se MCP será integração padrão;
6. multi-namespace e escopo por agente;
7. mascaramento/uso de valores de discriminador e amostras no prompt do compiler;
8. nome público, distribuição e import/package naming;
9. pacote inicial de fontes e backends, ordem e matriz CI realista;
10. schema versioning, migração de snapshots antigos e compatibilidade pública;
11. limites padrões de consultas/custo, payload e stale cache;
12. thresholds de aceite de eval e performance para declarar V1 pronta.

Gate 0 registra decisão, dono, evidência, alternativas e consequência de cada item. Os itens que afetam segurança/privacidade, publicação ou compatibilidade bloqueiam implementação correspondente; outros podem ser explicitamente adiados com escopo e comportamento padrão seguros.

## 12. Riscos e mitigação

| Risco | Efeito | Mitigação / evidência de saída |
|---|---|---|
| Port do protótipo carrega acoplamentos ocultos | falso senso de prontidão | inventário de dependências, fakes, conformance e comparação de relatórios contra cenários sintéticos |
| Inferência errada em fórmula/grão | resposta numericamente errada | override abrangente, validação no dado, casos negativos de eval e status `failed` explícito |
| Scanner ou perfil expõe dados | vazamento/custo | consultas agregadas, profiling opt-in, revisão de privacidade antes do LLM, tests que proíbem seleção de linhas |
| Snapshot parcial ativo | degradação de runtime | CAS, write-last pointer, fault injection e rollback verificado |
| Diferença de dialeto muda semântica | relações/fingerprints inconsistentes | AST SQL, golden tests e conformidade por fonte |
| LLM muda saída sem schema mudar | custo/variação inesperada | freeze por objeto e recompilação explícita, proveniência, bake-off |
| Relação plausível porém insegura | fanout e soma incorreta | LLM não aprova; match/cardinality/fanout calculados e `forbidden` respeitado |
| Avaliação com amostra enviesada | falso claim de ganho | casos diversos, pareamento, repetições, infraestrutura separada e limites de amostra explícitos |
| Dependências opcionais incham núcleo | instalação frágil | extras isolados, matriz de instalação mínima e cada extra |
| Segurança baseada em allowlist | acesso não autorizado | documentação e testes que deixam claro que ACL é responsabilidade da fonte/aplicação |

## 13. Release, compatibilidade e adoção

- Nome, licença, distribuição PyPI, versionamento semântico, Python suportado e política de depreciação são Gate 0.
- `0.x`/V1 deve ser marcado como compatibilidade ainda sujeita à decisão formal; não prometer estabilidade até API, modelos e formato de snapshot passarem pelo gate.
- Release candidate exige instalação limpa, docs de instalação/extras, demo sintética, migração/rollback, threat review e relatório QA.
- Adoção recomendada: shadow/dry-run → tool lado a lado com contexto existente → A/B → redução gradual do schema por flag → comparação em produção com carimbo de versão.
- Não habilitar publicação automática em aplicação de produção como consequência implícita da instalação.

## 14. Perguntas para revisão arquitetural

- Qual é o limite entre núcleo necessário para a primeira release e os módulos que podem permanecer extras?
- Qual backend será a referência da conformidade de storage e quais emuladores estarão disponíveis no CI?
- Quais thresholds e casos do eval são gates de release, e quem valida os gabaritos de negócio?
- Qual a política segura para discriminadores e eventuais valores de baixa cardinalidade enviados ao LLM?
- Como compatibilizar snapshots de versões futuras/anteriores sem impedir rollback?
- Qual é o modo oficial de publicação (manual CLI, job pós-deploy, ou ambos) e como auditar identidade?

## 15. Fonte de verdade e rastreabilidade

- Decisões D1–D37 e decisões em aberto: `decisions.md` anexado.
- Contratos e exemplos: `spec.md` anexado.
- Fases/testes preliminares: `implementation.md` anexado.
- Algoritmo opcional de diagnóstico: `diagnosis.md` anexado.
- Eval e medição: `evaluation.md` anexado.
- Diretrizes de qualidade de biblioteca/release: `SCE_LIBRARY_RELEASE_GUIDELINES.md` anexado.
- Auditoria da prontidão atual e roadmap P0/P1/P2: `release-diagnostic.md`.
- V1 estrutural atual: raiz do repositório, com escopo menor que o PRD.
- Plano de execução e checklist: `plan.md` e `todo.md` irmãos deste PRD.
