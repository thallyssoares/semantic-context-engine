# Diagnóstico — prontidão da SCE para uma primeira release pública

**Data da análise:** 2026-11-27  
**Referência:** `SCE_LIBRARY_RELEASE_GUIDELINES.md` v1.0, mais `spec.md`, `implementation.md`, `decisions.md` e o código desta branch.  
**Escopo:** diagnóstico e planejamento. Nenhuma arquitetura ou código foi alterado nesta análise.

## Resumo executivo

A SCE tem uma direção de domínio e um conjunto incomumente útil de decisões extraídas de produção. O repositório, porém, ainda é um protótipo inicial da camada estrutural, não um pacote instalável nem uma biblioteca pronta para terceiros. Os bloqueios mais próximos da adoção são reprodutíveis: o `pyproject.toml` não passa pelo parser TOML, o import de nível superior não oferece `SemanticEngine`, a demo falha ao publicar e a implementação do ponteiro ativo diverge do caminho namespaced documentado.

O runner customizado `python3 tests/test_increment1_e2e.py` passa seus casos atuais, mas isso não valida build, instalação fora do checkout, CI ou a maioria dos contratos do `implementation.md`. `pytest`, `build`, `twine`, Ruff e Mypy não estão disponíveis no ambiente analisado, e não há `pip` instalado. O teste unitário importa `pytest` e não pôde rodar. Portanto não há evidência de wheel/sdist, instalação independente ou release.

**Recomendação:** não começar por renomeação para `src/`, troca de backend, Rust ou uma matriz ampla de conectores. Primeiro fechar o escopo mínimo que tem valor para um consumidor, corrigir validade do pacote e contratos de publicação observáveis, e provar o quickstart a partir de wheel/sdist num ambiente limpo. A arquitetura completa descrita nos documentos pode continuar como roadmap pós-0.1 onde não for necessária para a fatia inicial.

## Inventário de estado com evidências

Legenda: `implemented` = comportamento confirmado no escopo observado; `partial` = existe código mas falta contrato, cobertura ou robustez; `missing` = não encontrado; `unknown` = não verificável com o ambiente atual; `not applicable` = fora do escopo decidido.

| Área | Estado | Evidência observada | Lacuna/risco | Prioridade / próxima ação |
|---|---|---|---|---|
| Decisões de domínio | `implemented` (documental) | `decisions.md` D1–D37, `spec.md`, `implementation.md`, `evaluation.md` e `diagnosis.md` no material de origem | São decisões/evidências de aplicação de produção, não prova de paridade da biblioteca; vários itens seguem abertos | P0: manter rastreabilidade e escolher escopo da primeira release |
| Modelos estruturais | `partial` | `semantic_layer/models.py` define snapshots, colunas, variantes e overrides; testes E2E exercitam snapshots estruturais | Classes manuais sem validação/serialização formal; modelos e enums também estão duplicados em `semantic_layer/__init__.py`; contratos semânticos/relacionais não existem | P0/P1: definir API/schema público mínimo; remover duplicação só com compatibilidade testada |
| API pública Python | `partial` | `SemanticEngine` está em `semantic_layer/config.py`; CLI e imports profundos existem | `from semantic_layer import SemanticEngine` falha (`ImportError`); não há README/contrato que declare imports suportados; `engine.registry` usado pela CLI não existe (engine armazena `_registry`) | P0: escolher import público real e testar API/CLI via pacote instalado |
| Sync estrutural | `partial` | `python3 tests/test_increment1_e2e.py` passou; inclui dry-run, idempotência, allowlist, adição, falha por key ausente e FQN/object_type | Só FakeSource/local; casos 1.5–1.14 não cobertos de ponta a ponta; resolução de versão por segundo força `sleep(1)` nos testes | P0: suite de contrato pública, falhas determinísticas, versão sem colisão e saída observável |
| Assertion de dry-run | `partial` / teste enganoso | `tests/test_increment1_e2e.py:47-65,155-156` procura `base_dir/demo/active.json` | `Registry.load_active()` lê `base_dir/active.json` por `StorageProtocol.read_json`; o teste não verifica o caminho real e pode passar mesmo se o ponteiro for criado | P0: corrigir path/assert e testar ausência/preservação do ponteiro real |
| Storage/registry | `partial`, bloqueador de integridade | `semantic_layer/registry.py:65-89,137-153`; filesystem local é o único backend | `load_active` lê ponteiro na raiz do storage, enquanto snapshots ficam em `_root/namespace`; `save_active` grava ponteiro antes do snapshot; writes sobrescrevem JSON e não implementam exclusividade/CAS. Namespaces podem compartilhar ponteiro; crash pode apontar para conteúdo ausente | P0: corrigir invariantes de namespace, snapshot imutável e ponteiro por último; depois adicionar fault/concurrency tests |
| Demo executável | `partial`, smoke falha | `PYTHONPATH=. python3 examples/demo/run_diff.py` falhou com `AttributeError: 'SS' object has no attribute 'published_at'` em `registry.py:145` | Exemplo não é caso de uso confiável; runtime/registry têm contrato divergente | P0: tornar um quickstart sintético executável e mantê-lo em CI |
| Sources | `partial` | `semantic_layer/sources/base.py` e `sources/fake.py` | Só fake; abstract contract é inconsistente: nomes `fqn` vs chaves, `describe_many` da base usa FQNs mas engine chama keys; source type desconhecido cai silenciosamente em FakeSource | P0 para release útil: escolher e provar uma integração de referência; erros explícitos para source não suportada |
| Normalização/SQL | `partial` | `semantic_layer/normalization.py` normaliza whitespace, fingerprint e extrai deps rudimentarmente | Não usa sqlglot apesar de dependency; não remove comentário de ferramenta de modo sintático; regex/heurísticas não cobrem os exemplos complexos/CTEs; contrato DDL best-effort está misturado a `ddl_error`/falha | P1 ou P0 conforme escopo: não prometer portabilidade SQL até golden tests por dialeto |
| Configuração | `partial` | `config.py` lê YAML simplificado, allowlist e URI local; exemplo `examples/demo/semantic.yaml` | Parser é manual e limitado; source desconhecido vira fake; storage ausente usa default embora D5 peça falhar sem storage; não há validação completa nem documentação de precedence | P0: schema/config pública pequena, defaults explícitos e erros acionáveis |
| Empacotamento / metadata | `missing` / bloqueador | `pyproject.toml:1-25`; `tomllib.loads` falha na linha 15 (`TOMLDecodeError`) por tabela inline inválida. Distribution `semantic-layer`, módulo `semantic_layer`; diretriz sugere `semantic-context-engine` e `semantic_context_engine`, ainda como proposta | Sem metadata parseável não se pode validar build; `devdependencies` não é grupo padrão de dev PEP 621; `test_paths` não é a chave usual do pytest; package discovery/layout ainda não verificados | P0: decidir distribuição/import/version/licença e corrigir metadata sem troca de backend automática |
| Dependências | `partial` / `unknown` | Metadata declara Pydantic, sqlglot, PyYAML; `rg` mostra que o core usa parser/manual models, não esses imports | Runtime deps aparentemente não exercidas; build/install não verificáveis. Não remover sem decidir contratos/roadmap | P0: auditar grafo por uso e extras realmente implementados |
| Testes/CI | `partial` | Runner customizado passa; `tests/test_increment1.py` tem casos unitários | `python3 tests/test_increment1.py` falhou por `ModuleNotFoundError: pytest`; `python3 -m pytest --version` não encontra pytest; não há `.github/workflows` | P0: ambiente reprodutível/CI limpo com testes, lint/types apenas após escolher ferramentas e critérios |
| Packaging smoke | `missing` / `unknown` | `python3 -m build`, `python3 -m twine`, pip não disponíveis (`No module named ...`) | Sem wheel/sdist, instalação fora do checkout ou inspeção de artefatos | P0: gerar e instalar ambos em venvs limpos; manter release sem credencial no CI comum |
| Docs de adoção | `partial` | `spec.md`, `implementation.md`, `decisions.md` e exemplos são documentação técnica de desenho | Não existe `README.md`, changelog ou contributing; docs predominam em português, quickstart não funciona | P0: README em inglês com problema, limites, instalação e quickstart testado; changelog mínimo |
| Licença/IP | `missing` | nenhum `LICENSE` localizado | Sem decisão e arquivo de licença não se deve apresentar o projeto como open source nem publicar | P0, depende do mantenedor: decidir licença e confirmar direitos sobre código/docs/dados/dependências |
| CI/release | `missing` | nenhum workflow `.github/workflows` localizado | Sem checks de PR, build artifacts, publisher OIDC, proteção de ambiente ou verificação pós-release | P1 antes de publicar; não criar nem executar publisher sem autorização específica |
| Enriquecimento, relações, serving, eval e diagnóstico | `missing` como implementação da biblioteca | Os contratos/algoritmos existem nos docs de origem, não nos módulos presentes | A promessa do pacote não pode sugerir que a arquitetura de produção já foi portada | Definir limite de produto no Gate 0; implementar apenas a fatia essencial para valor inicial |
| Rust / paralelismo | `unknown` e sem evidência de gargalo | nenhum benchmark do pacote; medições do protótipo são dominadas por I/O/LLM e registram concorrência limitada | Decidir linguagem ou processos agora seria especulativo | P2: medir; começar pelo modelo Python simples e bounded concurrency somente se necessidades/testes o justificarem |
| PyPI nome/versão | `unknown` | metadata atual se chama `semantic-layer` 0.1.0; guideline sugere nome e 0.1.0 condicional | disponibilidade no PyPI não foi checada; 0.1.0 atual pode já ter sido interpretada como versão de projeto, sem tag/release conhecida | P0: verificar índice e histórico de tags antes de reservar/definir versão |

## Comandos executados

| Comando | Resultado observado |
|---|---|
| `python3 tests/test_increment1_e2e.py` | Passou; oito linhas de sucesso para os caminhos cobertos (1.1–1.7; dois campos em 1.7). É um runner próprio, não pytest. |
| `python3 tests/test_increment1.py` | Falhou: `pytest` não instalado. |
| `python3 -m pytest --version` | Falhou: `No module named pytest`. |
| `PYTHONPATH=. python3 examples/demo/run_diff.py` | Falhou em publish: `StructuralSnapshot` recebido pela Registry não tem `published_at`. |
| `python3 -m semantic_layer.cli --help` | Passou; comprova apenas parser de ajuda, não comandos CLI. |
| `tomllib.loads(pyproject.toml)` | Falhou: TOML inválido na linha 15, coluna 20. |
| `from semantic_layer import SemanticEngine` | Falhou: símbolo não exportado no pacote raiz. |
| `from semantic_layer.config import SemanticEngine` | Passou; é import interno profundo. |
| `python3 -m build`, `python3 -m twine`, `python3 -m pip` | Indisponíveis neste ambiente; nenhum build/publicação executado. |
| `git status` na cópia compartilhada | Falhou: diretório é cópia de transferência, não checkout Git. Mudanças desta análise não foram feitas no código nem enviadas ao repositório. |

## Desalinhamentos e débitos técnicos a priorizar

1. **Contrato de storage e teste falso positivo:** corrigir primeiro o caminho do ponteiro e os asserts. O desenho diz `root/namespace/active.json`; código usa `root/active.json`. Também inverter ordem para snapshots completos antes do pointer swap e testar crash/overwrite. Isso é integridade de dados, não refatoração cosmética.
2. **Distribuição inexecutável:** TOML inválido impede tooling de packaging confiável. Resolver name/import/licença, dependências, python support e packaging com decisão registrada; não migrar automaticamente para Hatch/uv/`src` apenas por exemplo do guia.
3. **API sem fronteira:** `__init__.py` reimplementa modelos, normalization e registry; módulos duplicam. O consumidor não tem facade pública consistente, e CLI assume `engine.registry` inexistente. Definir API pública e centralizar implementação sem quebrar caminhos atuais que já possam estar sendo usados.
4. **Demo e testes não refletem promessa:** demo falha, suite unitária não roda neste ambiente e runner não valida artefatos instalados. Um caso de uso de instalação deve ser o principal gate de adoção.
5. **Fonte/config permissivas demais:** fallback silencioso para FakeSource pode gerar falsa confiança; parser limitado e storage default contradizem decisão de configuração explícita. Erros devem identificar claramente configuração/provider não suportado.
6. **Escopo do primeiro release não está fechado:** arquitetura de produção é ampla, mas o guideline recomenda primeira release delimitada. Não reduzir a SCE a um pacote sem valor; selecionar uma vertical de ponta a ponta com o mantenedor e explicar explicitamente o que fica fora.
7. **Licença e procedência:** são decisões do mantenedor, não escolhas técnicas automáticas. Confirmar IP e dependências antes de abrir/publicar.

## Decisões existentes a preservar quando compatíveis

- Allowlist explícita e separada de autorização do warehouse.
- Dry-run como padrão e publicação explícita.
- Snapshots imutáveis, ativo trocado atomicamente, runtime read-only e storage separado.
- `generated` e overrides humanos separados; precedência humana e conflito nunca apaga override.
- Incrementalidade por fingerprint e reuse de objetos/pares unchanged.
- LLM propõe/anota; código valida grão/colunas/relações; relações proibidas não são consultadas.
- Consultas do build somente agregadas, sob orçamento; profiling semiestruturado opt-in.
- Integrações/SDKs opcionais isolados do core; não colocar LangChain, cloud SDKs ou LLM provider no import do core.
- Nenhuma decisão de Rust/paralelismo antes de benchmark; nenhuma promessa de qualidade antes do eval.

## Roadmap recomendado até a primeira release pública

### P0 — Definir o que será prometido e fechar publicação/IP

1. Confirmar com o mantenedor a licença, procedência, identidade de distribuição e o nome do módulo público; verificar nome e histórico de releases/tags.
2. Selecionar a menor vertical que resolve uma tarefa real da SCE: fonte suportada, compilação/registro, leitura/serving e consumo independente; não publicar somente scaffolding vazio.
3. Delimitar explicitamente o que fica pós-0.1 (conectores adicionais, storage cloud adicional, adapters opcionais, diagnóstico, multi-namespace, etc.).
4. Aprovar contratos públicos e compatibilidade/versionamento de snapshots que a vertical escolhida exige.

### P0 — Recuperar integridade e um caso de uso funcional

1. Corrigir/testar isolação de namespace, snapshots imutáveis, pointer-last e rollback/falha injetada no backend local.
2. Corrigir o teste de dry-run para inspecionar exatamente o path usado pela Registry; adicionar testes de path/namespace.
3. Corrigir o demo quebrado e provar `sync → publish → load/resolve` sem mutação privada manual.
4. Corrigir contract do source, falha para provider desconhecido e divergência CLI/API; testar os comandos usados no quickstart.
5. Decidir pelo menos uma fonte/storage/LLM path que ofereça valor de uso real; FakeSource continua para testes e demo, nunca é fallback silencioso de provider desconhecido.

### P0 — Tornar o pacote instalável e API previsível

1. Tornar `pyproject.toml` válido e buildável; decidir nome, Python mínimo, metadata, deps/extras, versão e backend por necessidade observada.
2. Definir facade pública com import documentado, tipos/exceções/side effects e contrato sync/async/concurrency; nenhuma API deve iniciar rede/credencial no import.
3. Remover a duplicação de `__init__.py` somente como mudança de compatibilidade coberta por testes, preservando os módulos internos se conveniente.
4. Testar wheel e sdist em ambiente limpo fora do checkout e rodar quickstart instalado. Não usar editable install como única prova.

### P1 — Qualidade e documentação profissional

1. Reproduzir ambiente de dev/CI; rodar unit/integration/contract tests; adicionar lint/type checker apenas após escolha; declarar matriz Python que realmente passa.
2. README em inglês, quickstart, limites, configuração, fontes/integrações suportadas, instalação de extras; changelog inicial e docs de segurança/ACL.
3. Criar exemplos sintéticos testados; não portar dados, nomes ou código proprietários sem autorização.
4. Adicionar CI sem secrets para testes, build e smoke do pacote; separar permissões de publicação.

### P1 — Release engineering, com aprovação explícita

1. Preparar `LICENSE`, versão/tag, conteúdo wheel/sdist e changelog após decisão do mantenedor.
2. Revisar actions/workflow, permissões mínimas, tags protegidas e trusted publishing OIDC; testar publishers só após autorização e configuração do mantenedor.
3. Ensaiar TestPyPI apenas com autorização; inspecionar instalação; requerer aprovação explícita antes de publicar produção.
4. Pós-release: validar instalação via PyPI e registrar URL, hash/versão e resultado; não retentar publicação parcial sem inspecionar estado.

### Pós-0.1 / P2

Snowflake/BigQuery/Redshift adicionais, GCS/S3 se não necessários à vertical, LangChain/MCP, diagnóstico, evals de produção, múltiplos namespaces, busca semântica e otimização Rust/processos podem avançar quando demanda, risco ou benchmark justificar. A suíte sintética/contratual essencial à primeira vertical continua obrigatória.

## Questões para decisão do mantenedor

1. Qual vertical de produto é indispensável para dizer que a primeira release entrega valor SCE, e qual fonte é o primeiro backend real?
2. Qual é o nome final da distribuição e do import público? O nome sugerido pelo guia ainda requer checagem.
3. Qual licença, e existe autorização para abrir o código e documentos transferidos do protótipo de produção?
4. Quais conectores/storage/adapters podem ficar fora de 0.1 sem tornar a lib inútil?
5. API é sync-first? Quais requisitos reais de concorrência/resource lifecycle precisam entrar no contrato inicial?
6. A primeira release pode expor uma API experimental `0.x`, ou há uma exigência de estabilidade maior?

## Critério de saída do diagnóstico

O trabalho de diagnóstico está completo quando escopo, proprietários das decisões, licença/IP e API mínima estiverem esclarecidos; os itens P0 estiverem ordenados; e qualquer bloco de produção de terceiro tiver decisão segura. Esta análise não aprova criação de release, tag, publicação PyPI, mudança de licença, visibilidade ou segredo.
