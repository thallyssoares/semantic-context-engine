# Plano de Planejamento — Semantic Context Engine como biblioteca

> **Estado:** o mantenedor autorizou fechar o MVP inicial no GitHub em 2026-11-27. Trabalho deve ocorrer apenas em `work/structural-hardening`; `main` e PyPI não estão autorizados.
>
> **Regra de commits:** commits atômicos, um por item de implementação aprovado, sem `Co-Authored-By`. Mensagens exatas serão definidas quando a fase técnica for autorizada.
>
> **Fluxo de implementação futuro:** implementar → testar → revisar código → QA independente → registrar evidência → commit → próximo item. Se regressão surgir, parar e corrigir antes de avançar.
>
> **Branch:** nunca trabalhar diretamente na `main`. Criar/usar branch explicitamente autorizada e atualizada para cada conjunto de trabalho. Não executar fetch/pull/checkout neste plano de planejamento.
>
> **Conclusão futura:** item só conclui quando seguir contratos aprovados, testes comportamentais passarem, review independente não deixar bloqueio e evidência/artefato estiverem anexados ao item.

## Contexto geral

Extrair para uma biblioteca reutilizável a arquitetura da Semantic Layer/SCE que já foi operada em produção e está documentada nos anexos do projeto. A V1 atualmente no repositório é um começo estrutural com FakeSource; ela não representa o sistema completo. A implementação deve preservar evidências e falhas aprendidas, eliminando acoplamento com a aplicação sem inventar decisões ainda abertas.

## Regra para esta etapa

Implementar somente o corte de MVP descrito no PRD; atualizar plano/checklist junto com a implementação. Não publicar snapshots em ambientes do usuário, não publicar no PyPI, não escolher licença/IP/nome público unilateralmente e não alterar `main`. Builder implementa e QA revisa independentemente, com evidência reproduzível.

## Corte de entrega — MVP utilizável no GitHub

### Setup inicial

1. Packaging válido e construível, dependências runtime/dev corretas, instalação limpa do artefato e import público documentado.
2. Uma configuração mínima clara, validação de erros e `Source` público consistente por chave; provider desconhecido falha explicitamente.
3. Storage local namespaced com snapshot imutável gravado antes da troca do ponteiro; falha ou candidato incompleto mantém o ativo anterior.
4. Fluxo estrutural completo: source → dry-run/diff → publish explícito → carregar/inspecionar snapshot; CLI e API chamam a mesma implementação.
5. Testes de contrato/falha e demo/quickstart funcionando fora do checkout, mais README de limites e extensão de Source.

### Critérios de pronto do MVP

- Consumidor instala wheel, importa API pública e completa o quickstart fora do repositório.
- Execução repetida sem alteração resulta em `no_changes`; dry-run não grava ativo; publicação grava snapshot e depois ponteiro no namespace correto.
- Source que omite/falha objeto da allowlist bloqueia publicação e deixa versão/objetos ativos intactos.
- Implementação de Source de referência não é FakeSource e não depende de warehouse ou credenciais reais; limitações explícitas.
- Comandos de testes, build e CLI têm resultados verificados e reprodutíveis.
- QA independente aprova os contratos do MVP. Merge na `main`, licença e publicação pública continuam fora do escopo autorizado.

### Evoluções fora do MVP

LLM/semântica inferida; métricas/fórmulas; relações, hierarquias e fanout; storage cloud e concorrência distribuída; conectores de warehouse; overrides e conflitos avançados; serving/cache/adapters de agente; MCP; diagnosis/evals avançados; paralelismo e aceleração Rust. Reavaliar cada item por demanda e segurança, sem tornar a arquitetura do protótipo uma lista automática de features da biblioteca.

## Ordem de prioridade para a primeira release pública

`SCE_LIBRARY_RELEASE_GUIDELINES.md` orienta a meta como biblioteca profissional instalável e sustentável, sem exigir todo um ecossistema antes de 0.1.0. A análise atual está em `release-diagnostic.md`. Essa sequência sobrepõe a ordem dos incrementos mais amplos quando eles não forem necessários ao valor do primeiro release:

1. **P0 — Delimitar promessa e direitos:** licença/IP, nome e import público, versão/histórico, usuário e tarefa resolvida, integração vertical mínima.
2. **P0 — Integridade e caso real:** namespace/ponteiro/snapshot, dry-run real, falha/rollback e demo/quickstart de ponta a ponta.
3. **P0 — Package/API:** pyproject parseável, build reproduzível, API pública definida e instalação wheel/sdist fora do checkout.
4. **P0 — Valor da biblioteca:** uma source/storage path escolhida pelo mantenedor que demonstre source → compile/publish → load/serve. FakeSource fica como fixture e não como fallback silencioso de provider desconhecido.
5. **P1 — Adoção e qualidade:** testes/CI com matriz suportada, README em inglês, extras reais, limites e erros documentados, changelog e contribuição mínima.
6. **P1 — Release engineering:** build e smoke no CI, publisher protegido com OIDC/teste opcional TestPyPI; requer autorização específica antes de publicar.
7. **P2 — Evolução pós-0.1:** fontes/backends adicionais, adapters, diagnóstico, medições de produção, paralelismo ou aceleração nativa conforme demanda e profiling.

Não mudar para `src/`, migrar backend, renomear import, remover dependências ou reimplementar módulos apenas para copiar exemplos do guia. Primeiro provar o problema, decidir compatibilidade e comparar o custo da mudança.

## Gate 0 — Congelar o baseline e fechar decisões que bloqueiam desenho

### O problema

Há documentos extensos com decisões D1–D37 e evidência de produção, mas também oito open decisions explícitas, decisões de distribuição ainda ausentes e uma V1 local menor. Sem reconciliar a fonte de verdade, um plano de implementação pode transformar hipótese em contrato.

### O que fazer

1. Registrar como fontes de verdade os cinco anexos e o commit da V1 no GitHub; separar claramente evidência de produção, decisão, hipótese, requisito e comportamento já implementado.
2. Criar uma matriz de rastreabilidade `requisito → D# / seção de fonte → evidência → fase → teste futuro` para todo requisito que entre na V1.
3. Em sessão de revisão arquitetural, fechar ou adiar explicitamente: migração para retirar schema do prompt; gatilho/identidade de publicação; necessidade de métricas/analysis patterns; busca/embeddings; posição do MCP; multi-namespace/escopo por agente; política de dados sensíveis para discriminadores/amostras; nome/package/import/distribuição; pacote de fontes/storage; versionamento/migração de snapshots; limites de custo/payload/cache; thresholds de eval e desempenho.
4. Para cada item, registrar decisão, responsável, evidência, opções descartadas e consequência; `defer` exige comportamento default seguro e fase/condição de reabertura.
5. Revisar coerência entre `spec.md`, `implementation.md`, `decisions.md`, `evaluation.md` e `diagnosis.md`; registrar conflitos como questões, sem resolvê-los por inferência.
6. Aprovar explicitamente o escopo de V1 e o que fica fora dela. A primeira release deve entregar uma vertical útil sem exigir toda a arquitetura avançada.
7. Mantenedor decide licença e confirma direitos sobre código, documentação, exemplos e quaisquer artefatos derivados da aplicação de produção.
8. Mantenedor decide nome de distribuição/import e release versioning após checar PyPI e histórico real de tags/releases.
9. Registrar a vertical mínima de valor (source/storage/caminho de serving) e os módulos adiados; FakeSource sozinho não conta como integração de adoção.

### Como validar

Revisão humana da matriz e do registro de decisões; não há teste automatizado neste gate. Critério: nenhuma decisão em aberto que afete segurança, privacidade, formato persistido, API pública ou publicação permanece sem decisão/adiamento seguro.

### Saída

PRD revisado, matriz de rastreabilidade, registro de decisões atualizado e lista de questões adiadas com owner e gatilho de reabertura.

## Gate 1 — Contratos públicos, threat model e arquitetura de referência

### O problema

Implementação simultânea de modelos, providers e storage antes de estabilizar limites pode criar APIs incompatíveis e comportamento de falha ambíguo.

### O que definir

1. Fechar API pública inicial (`SemanticEngine`, factory/config, `sync`, `load_view`, tool pura, CLI) e quais símbolos são estáveis.
2. Fechar schemas Pydantic, enums/status, campos obrigatórios/opcionais, fingerprint e compatibilidade/migração de snapshot.
3. Fechar protocolo `Source` e `SourceCapabilities`, com semântica de read-only, descrição, DDL best-effort e execução de agregado.
4. Fechar protocolo `Storage` e garantias de exclusividade, CAS, listagem, consistência e erros.
5. Fechar protocolo `StructuredLLM`, saída estruturada, retry/timeout e proveniência sem cliente obrigatório.
6. Fazer threat/cost/privacy model: ACL independente de allowlist, credenciais, dados enviados ao LLM, SQL gerado, logging e limites.
7. Desenhar os fluxos e estados de erro: sync, publish, rollback, runtime stale cache, override conflict e partial diagnostic.
8. Especificar dependências mínimas/extras e matriz Python/OS/CI após decisão de empacotamento.
9. Corrigir metadata de packaging em decisão explícita: TOML parseável, dist/import names coerentes, runtime/dev deps, scripts e package discovery; validar wheel/sdist em ambiente limpo antes de escolher qualquer migração de backend/layout.
10. Definir a facade importável de consumidor e testar API pública; não usar import deep como quickstart sem declará-lo como contrato.

### Como validar

Review arquitetural de contratos com exemplos sintéticos; threat model revisto por QA/segurança antes do código de fontes e LLM. Critério: qualquer consumidor consegue distinguir dry-run/published/no_changes/failed e runtime fresh/stale/unavailable sem inferir estado.

Também exigir parse TOML e build wheel/sdist verificáveis depois de definir os campos, import de API pública sem rede/credenciais no import e checklist de conteúdo do pacote.

### Saída

ADR/diagramas, schemas aprovados, tabela de erros, threat model e contrato de compatibilidade versionado.

## Gate 2 — Reprodutibilidade da aplicação de origem e baseline do eval

### O problema

Resultados medidos na aplicação real não são automaticamente reproduzíveis pela biblioteca, e dados reais não podem virar fixtures inadvertidamente.

### O que fazer

1. Derivar fixtures sintéticos anonimizados que reproduzam cada classe de problema: grão, taxa, fanout, discriminador, linhagem, ambiente divergente, sparsity, override e falha de permissão.
2. Criar fake source/storage/LLM determinísticos a partir dos contratos aprovados.
3. Converter casos de `evaluation.md` para gabaritos sintéticos validados por humano, sem valores/namespaces de produção.
4. Definir conjunto pocket/core, timeout por caso, repetições, concorrência e relatório pareado conforme decisões do Gate 0.
5. Salvar baseline de A/B sem catálogo e com catálogo em fixture/modelo fake; indicar claramente que é harness de biblioteca, não resultado de qualidade de modelo real.

### Como validar

Fixtures não contêm dados identificáveis; execuções repetidas com fakes são idênticas; erro de infraestrutura é excluído de ambos os lados da comparação; relatórios explicam denominadores e casos não comparáveis.

### Saída

Harness de eval aprovado, casos com gabarito, baseline versionada e protocolo para futura medição real.

## Gate 3 — Scaffold e camada estrutural determinística

### O problema

A V1 atual é insuficiente para garantir serialização, idempotência, fingerprint, falha parcial ou publicação segura por contratos públicos.

### O que implementar (somente após Gates 0–2)

1. Estruturar módulos conforme arquitetura aprovada, sem criar dependência circular ou pipeline paralelo na CLI.
2. Implementar modelos/config, FakeSource sintética e MemoryStorage.
3. Implementar normalização, parsing/canonicalização sqlglot com comentários removidos, dependências sem CTE/self/duplicata e fingerprint conforme campos ratificados.
4. Implementar diff preciso e preservação byte-a-byte de objetos unchanged, incluindo `discovered_at`.
5. Implementar sync público como dry-run padrão, relatório determinístico e publicação única quando habilitada.
6. Cobrir critérios 1.1–1.14 do anexo `implementation.md`, adicionando regressões públicas para os defeitos já vistos (allowlist parcial, storage configurado, branch de publish, fingerprint-only changes, no monkeypatch de atributos privados).
7. Não prosseguir se os testes só exercitarem helpers privados; cada critério deve testar caminho público ou justificar por que contrato interno é adequado.
8. Corrigir o teste dry-run para conferir o path real do ponteiro. A implementação atual escreve/lê active em storage root enquanto snapshots usam namespace; o alvo documentado é namespace isolado e snapshot persistido antes de trocar ponteiro.
9. Garantir que demo e quickstart publicados funcionem sem acesso ao checkout, e que teste de publicação não passe por snapshot com `published_at` incompatível.

### Como validar

`pytest -q`; demo reproduz relatório de primeira sync e `no_changes`; testes confirmam ausência do ponteiro no path correto, namespace isolado, falha preserva ativo e versão não é sobrescrita. QA reproduz os casos críticos sem preparação manual do engine. O quickstart deve rodar em pacote instalado, fora do diretório do projeto.

### Saída

Incremento estrutural aprovado pelo Builder e QA, com evidência de relatório e snapshots sintéticos.

## Gate 4 — Storage e garantias de publicação

1. Implementar MemoryStorage e filesystem local primeiro; aplicar mesma suíte de conformidade.
2. Testar criação exclusiva, CAS concorrente, falha injetada entre objetos e ponteiro, ordem de gravação, rollback e listagem paginada.
3. Implementar backends cloud apenas na ordem aprovada, com extras separados, emuladores em CI e testes reais condicionados por env.
4. Criar instruções IAM para runtime read-only e publisher write-minimal; testar ambas as identidades.
5. Confirmar que bucket/prefix dedicado e ausência de storage são erros claros, nunca default silencioso.

**Saída/aceite:** suíte comum verde em cada backend suportado; nenhum cenário parcial expõe novo ativo; revisão de IAM anexada.

## Gate 5 — SQL portátil e conectores de fonte

1. Estabilizar AST builders em `sources/sql.py`, com parâmetros seguros e allowlist de expressões/funções.
2. Rodar fonte fake e DuckDB local na suíte conformance como primeira prova de semântica.
3. Implementar cada connector na ordem decidida; não marcar capability suportada sem teste de contrato e evidência de query plan/custo relevante.
4. Validar metadados, DDL permitido/negado, tipos, comentários, semiestruturado, constraints e fallback quando capability ausente.
5. Para cada dialeto, gerar golden tests de regex, datas, JSON, amostragem, normalização e agregados.
6. Impor read-only, limites de consulta e só agregados; BigQuery dry-run/teto bytes antes de executar; source relacional sempre com timeout e estratégia read replica aprovada.
7. Testes de integração com credenciais reais são opcionais, segregados e nunca default de CI.

**Saída/aceite:** suíte conformance aprovada por connector; testes provam ausência de linhas cruas e limites pré-execução.

## Gate 6 — Enriquecimento semântico e fórmula confiável

1. Implementar `StructuredLLM` e cliente de execução por sync; não reconstruir cliente a cada chamada.
2. Separar prompts por taxonomia, famílias/roles e síntese, com contexto de um objeto por vez.
3. Validar todas as colunas citadas e descartar saída que invente nomes ou falhe schema.
4. Implementar conferência de grão com contagens agregadas, NULL conforme decisão D22 e no máximo uma tentativa corretiva.
5. Implementar taxa como `non_additive_measure` e fórmula `recompute_from`; exigir evidência/cobertura e representar dúvida como limitação, nunca fato confirmado.
6. Respeitar overrides de fórmula; testar conflito e recálculo com casos de eval que distinguem colunas líquida/bruta.
7. Limitar timeout/retries/custo e produzir status `enrichment_failed`; erro impede publicar entidade inconsistente.
8. Fazer bake-off em schema sintético pequeno e largo; fixar modelo/prompt em proveniência e permitir recompilação explícita.

**Saída/aceite:** testes determinísticos com FakeLLM, testes de falha do provedor, nenhum nome de coluna inventado servido e casos de fórmula aprovados.

## Gate 7 — Relações, hierarquias e confiança

1. Derivar candidatos por igualdade de nomes, variantes/discriminadores, constraints declaradas e linhagem.
2. Normalizar chave/tipos segundo D25 e eliminar chaves compostas apenas temporais.
3. Medir match por lado, cardinalidade e fanout com agregados; emitir veredictos diferenciados e motivo.
4. Tratar LLM como anotador/propositor; validar cada proposta pelo mesmo pipeline; nunca converter proposta em `accepted` diretamente.
5. Aplicar `forbidden` antes de consultas; exigir `reason` e persistir como override.
6. Reaproveitar relações de pares inalterados e recalcular somente com mudança ou flag explícita.
7. Implementar hierarquia por dependência funcional, redução transitiva e grão por discriminador conforme casos sintéticos.
8. Cobrir N:1, N:N/fanout, match baixo, sem permissão (`not_checked`), environment mismatch e propostas rejeitadas.

**Saída/aceite:** evals provam que relações inseguras não são silenciosamente servidas como seguras; pares proibidos geram zero query.

## Gate 8 — Overrides, registry, CLI e operações

1. Separar artefatos generated e overrides no layout aprovado.
2. Implementar pull/review/push com validação completa, precedência humana, conflitos persistentes e trilha de proveniência.
3. Implementar inspect, activate/rollback, dump e relatórios chamando os mesmos serviços que API.
4. Confirmar dry-run sem escrita remota e publish explícito; controle de identidade/auditoria segue decisão do Gate 0.
5. Testar snapshot antigo, schema incompatível, conflito de CAS, versão faltante e ponteiro inválido.

**Saída/aceite:** operador consegue inspecionar e reverter sem alterar payload imutável; nenhum override inválido é apagado.

## Gate 9 — Runtime, cache, tool e adapters

1. Implementar `load_view` imutável, cache TTL e políticas fresh/stale/unavailable.
2. Implementar índice/detalhe, limite de objetos, seleção de colunas, relações completas entre solicitados e referências compactas para outros.
3. Aplicar budget de payload e testar objeto largo; detalhes longos só sob demanda.
4. Implementar função pura e bloco de instrução curto; tool desativada mantém prompt byte a byte inalterado.
5. Desenvolver LangChain/LangGraph/MCP somente conforme prioridade ratificada e em extras opcionais.
6. Gravar versão do snapshot/flags no contexto de turno sem dependência de um framework específico.

**Saída/aceite:** teste de runtime com storage indisponível confirma fallback explícito; prompt e payload obedecem aos contratos; smoke de cada adapter opcional.

## Gate 10 — Eval, medição e diagnóstico

1. Rodar pocket em CI e core antes de release/decisão A/B; comparar caso a caso e 3 repetições se aprovado no Gate 0.
2. Manter abordagem/fatos determinísticos separados de ressalvas julgadas por LLM; timeout do juiz não trava a rodada.
3. Excluir infraestrutura do denominador de ambos os lados; reportar tokens, latência, tools, SQL e casos excluídos.
4. Adicionar checagens sem gabarito e carimbo de catálogo/flags; calibrar contra eval antes de usá-las como métrica de decisão.
5. Diagnóstico é módulo extra, implementado após orçamento, privacidade e contratos de source estarem aprovados; respeitar no máximo 14 queries padrão apenas se esse limite for ratificado.
6. Não declarar valor de produto por métrica isolada; reportar efeito, incerteza, amostra e regressões.

**Saída/aceite:** protocolo e relatórios reproduzíveis; thresholds de release registrados antes de avaliar candidato.

## Gate 11 — Empacotamento, release candidate e adoção

1. Confirmar nome/distribuição/licença/import, versões Python e matriz OS aprovada.
2. Validar build wheel/sdist, instalação limpa core e instalação individual de cada extra.
3. Revisar README em inglês técnico, quickstart sintético, configuração sem segredo e documentação de limites/segurança.
4. Executar security review, QA da suíte completa, API compatibility e migração de snapshot.
5. Preparar release candidate e plano de rollout: dry-run/shadow, lado a lado, A/B e retirada gradual do schema atrás de flag.
6. Deploy/uso em produção requer decisão própria da aplicação; o plano da lib não publica nem ativa automaticamente.
7. Inspecionar conteúdo wheel e sdist para assets de runtime, excluir secrets/dados/artefatos de desenvolvimento; instalar ambos separadamente em venv limpo.
8. CI comum não recebe token PyPI nem permissão de release; publicação OIDC protegida em job/ambiente separado, só com autorização específica.

**Saída/aceite:** pacote instalável, documentos revisados, gates técnicos verdes e plano de rollback comprovado.

## Ordem de execução recomendada

1. Gate 0 — impede decisões implícitas e fixa V1.
2. Gate 1 — estabiliza contratos antes de dividir trabalho de implementação.
3. Gate 2 — garante reprodução sintética e eval independente de ambiente real.
4. Gate 3 — estrutura/fake antes de conectores e LLM.
5. Gate 4 e Gate 5 — persistência e fontes confiáveis antes de compilar semântica.
6. Gate 6 e Gate 7 — inferência semântica e relações dependem dos contratos/custo de fonte.
7. Gate 8 e Gate 9 — publicação e consumo usam snapshots/conteúdo já validados.
8. Gate 10 — mede resultado sobre integração utilizável.
9. Gate 11 — release somente após compatibilidade, segurança e QA.
10. Diagnóstico e fontes relacionais podem sair após a primeira V1 se os gates de produto assim decidirem.

**Corte de escopo:** Gates de storage remoto, múltiplos conectores, LLM completo, relações avançadas, diagnosis e adapters não são automaticamente bloqueadores do PyPI. O Gate 0 deve ligar cada módulo à vertical de valor escolhida; o que não for necessário entra em roadmap pós-0.1 sem reduzir os contratos críticos de segurança/integridade da vertical.

## Regra de handoff ao Builder e QA

Não encaminhar este plano como tarefa de codificação ainda. Após aprovação do Gate 0 e Gate 1, abrir um pacote pequeno por incremento com: branch indicada, arquivos exatos, decisões/ADRs, critérios numerados e observáveis, comando de teste, riscos, artefatos de evidência e definição de concluído. Builder implementa; QA recebe critérios independentes e tenta reproduzir sem alterar o teste para fazê-lo passar. Relatos sem diff/código e sem comando reproduzível não são evidência.
