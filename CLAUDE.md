# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Idioma

**Código em inglês, texto em português do Brasil.** A divisão é rígida:

- **Inglês**: todo identificador — variáveis, funções, métodos, classes, módulos, pacotes,
  argumentos, constantes, tabelas, colunas, chaves de JSON, rotas e nomes de arquivo.
- **Português do Brasil**: comentários, docstrings, prompts (`SYSTEM_PROMPT` e afins), mensagens
  de erro e de log voltadas ao usuário, READMEs, `.env.example` e commits.

Nomes de teste seguem a regra do código: função `test_*` em inglês, docstring e mensagem de
assert em português.

## Comandos

Tudo abaixo roda de `resume-agent/`, exceto o `./start.sh` (raiz) e o bloco do `resume-ai/`.

```bash
./start.sh                  # sobe a stack inteira (compose + migrações + API + webui), backend Python
./start.sh --java           # idem com o backend Java (resume-ai) no lugar do Python — nunca os dois
./start.sh --seed           # + ingere resumes_samples/ se a base estiver vazia
./start.sh --build          # força uv sync + npm install
./start.sh --no-reload      # uvicorn sem --reload
# Windows: .\start.bat (wrapper do start.ps1, mesmas flags com -Java/-Build/-Seed/...)

cd resume-agent
uv sync
docker compose --env-file .env -f ../infra/docker-compose.yaml up -d   # Postgres :5432 + MinIO :9000/:9001
uv run alembic upgrade head              # schema (obrigatório antes de subir a API)
uv run uvicorn resume_agent.api:app --reload   # só a API
uv run python -m resume_agent            # API numa thread + REPL do agente no terminal

uv run pytest                            # evals pulados por padrão (addopts -m "not eval")
uv run pytest -m eval                    # evals de verdade: chamam LLM e embeddings
EVAL_METRICS_PATH=m.jsonl uv run pytest -m eval   # + JSONL por turno (tests/eval_metrics.py)
uv run pytest tests/test_guardrails.py::test_x -k nome   # um teste só
uv run ruff check . && uv run ruff format .

uv run alembic revision -m "descrição"   # migração nova (SQL à mão; nada de autogenerate cego)
uv run alembic downgrade -1

cd ../resume-webui && npm run dev        # Vite :5173

cd ../resume-ai                          # versão Java
./mvnw package -DskipTests               # target/resume-ai-0.1.0.jar (Flyway migra na subida)
java -jar target/resume-ai-0.1.0.jar     # lê resume-ai/.env do diretório atual
./mvnw test                              # determinísticos (banco <db>_ai_test, bucket mockado)
./mvnw test -Peval                       # evals: LLM e embeddings de verdade
./mvnw test -Dtest=GroundingGuardrailTest   # uma classe (os @Nested só rodam sem -Dtest)

cd ../contract-tests && npm test         # contrato HTTP contra o backend no ar (BASE_URL, padrão :8000)
```

Compartilhado pelos dois backends, na raiz: `infra/docker-compose.yaml` (o `name: resume-agent` fixo
mantém os volumes antigos — não mude), `resumes_samples/` e `contract-tests/`.

Os **modelos são externos e não sobem pelo compose**: qualquer endpoint compatível com a API da
OpenAI, configurado em `MAIN_MODEL_BASE_URL`, `WORKER_MODEL_BASE_URL` e `EMBEDDING_MODEL_BASE_URL`.
O código não tem valor padrão para modelo, endpoint, chave nem provider: variável faltando é erro
na subida. O nome do modelo é o id que o endpoint expõe (`GET /v1/models` lista).
A stack sobe sem eles; chat e ingestão falham até voltarem.

`cp resume-agent/.env.example resume-agent/.env` é pré-requisito de tudo. O `.env.example` é a
documentação viva das variáveis — mudou config, atualize-o.

## Arquitetura

Três projetos: `resume-agent/` (Python 3.13, FastAPI + LangChain/LangGraph, :8000),
`resume-ai/` (Java 21, Spring Boot 4 + Spring AI 2 + JPA/Hibernate + Flyway, :8000 — o mesmo backend
reescrito, sobe **no lugar** do Python) e `resume-webui/` (Vite + JS puro + marked, :5173, chat que
renderiza markdown e abre o PDF ao lado). A webui não pode depender de qual backend está no ar.

### Camadas do agent (a regra é rígida)

```
api/routers/   → HTTP fino: só traduz request/response, zero regra de negócio
api/schemas/   → Pydantic v2, um módulo por router
api/errors.py  → erro de domínio → status HTTP (único lugar que conhece códigos)
services/      → regra de negócio, chamável fora do FastAPI
db/repositories.py, db/vector_store.py → queries; db/errors.py não vaza ORM/driver
guardrails/    → o que a base recusa receber e o que o agente recusa responder
agent.py       → as 4 tools + middlewares; o texto do prompt vive em prompts/
prompts/       → system_prompt.md, carregado por `prompts.render` (variáveis `$nome`)
infra/model.py → factory de modelos (papéis MAIN_*/WORKER_*/EMBEDDING_*, tudo do .env)
infra/observability.py → único liga/desliga do Langfuse
```

Regra de negócio nova vai em `services/`, nunca no router. Endpoints são `def` síncrono de
propósito (threadpool do FastAPI) — não converta para `async` sem necessidade real.

### RAG agêntico com 4 tools

O agente decide **se** e **como** busca; não há recuperação obrigatória. As quatro existem porque
nenhuma sozinha resolve:

| Tool | Como | Por quê |
|---|---|---|
| `find_in_resumes` | vetorial, cosseno, melhor trecho de cada candidato (8) | experiência, tech, formação |
| `find_candidate_by_name` | textual em SQL, sem acento, fora de ordem | embedding não recupera pessoa por nome |
| `count_candidates_by_skill` | contagem literal em SQL (ILIKE, distinct por candidato) | número por tecnologia sem chute do modelo |
| `list_resumes` | inventário completo, sem embedding | "quantos", "nenhum", contato |

Só `list_resumes` e `find_candidate_by_name` autorizam o agente a afirmar que alguém **não** está
na base. O `SYSTEM_PROMPT` mora em `prompts/system_prompt.md`, é numerado em ordem crescente (1-17) e as regras 10-11
travam o formato exato do link de PDF (`/candidates/<candidate_id>/resume`) — a webui depende desse
formato para virar botão de visualização. As regras 12-14 travam do mesmo jeito o formato da fence ` ```chart ` — o
`markdown.js:extractCharts` da webui depende dele pra desenhar o gráfico. Mexer no prompt exige
rodar `pytest -m eval` — inclusive mexer no **recuo**: o `agent.py` reaplica 4 espaços em
toda linha ao carregar o arquivo, e sem eles o eval de gráfico quebra (3 execuções, 3 falhas).

### Guardrails são código, não prompt

| Guardrail | Onde | Efeito |
|---|---|---|
| Injeção de prompt (regex, determinística) | `ingestion_service._prepare` | `422` no upload |
| Critério protegido (classificador LLM, **falha aberto**) | middleware `before_agent` | encerra o turno, zero tool calls |
| `MAX_RESUME_PAGES` (4) | `_prepare` | `422` |
| `MAX_TOOL_CALLS_PER_QUESTION` (5) | `ToolCallLimitMiddleware`, `exit_behavior="continue"` | bloqueia a busca excedente, responde com o que tem |
| Grounding (regex + contagem, determinístico) | middleware `after_model` | descarta a resposta e manda o modelo buscar; na segunda falha do turno, desiste |
| Link de PDF falso (regex) | mesmo `after_model` | nome de arquivo anunciado como link manda buscar de novo, mesmo tendo havido busca |
| Gráfico degenerado (JSON + contagem) | mesmo `after_model` | poda categoria de valor 0; sobrando menos de 2, remove a fence — a resposta em texto fica |

O de grounding é a versão em código das regras 5, 7 e 14 do prompt: o modelo responde
perguntas de recomendação inteiras com zero tool calls, inventando candidato, link de PDF e número
de gráfico. Ele conta as tool calls desde a última `HumanMessage` — busca de turno anterior não
fundamenta resposta do turno atual — e procura na resposta três sinais de afirmação sobre a base:
nome próprio de pessoa, `/candidates/<id>/resume` e fence ` ```chart `. Erra para o lado de
bloquear; saudação, instrução de API e a recusa do guardrail de critério protegido passam porque
não citam nenhum dos três. Pelo mesmo motivo o agente usa `get_factual_model()` (temperatura 0):
com temperatura de conversa ele prefere opinar de cabeça a buscar.

As outras duas barreiras do mesmo middleware nasceram de regra que o prompt não segurava. O link
falso é `find_in_resumes` mostrando o nome do arquivo nos metadados e o modelo o promovendo a
endereço (`Link para baixar o PDF: curriculo_fulano.pdf`) — a webui não vira aquilo em botão. O
gráfico degenerado é a regra 13 em código: menos de duas categorias com valor não compara nada, e
tentar segurar isso pela redação do prompt quebrou o eval de gráfico duas vezes, porque mexer no
texto de uma regra desregula outra. Esse é reparo, não recusa: a fatia de valor 0 sai do `data` e o
resto do gráfico fica — descartar a fence inteira por causa de uma categoria zerada tirava da tela
as que valiam, que é o caso comum na pizza de aderência ("GenAI": 0 no meio de três medidas). Só
sobrando menos de duas categorias a fence sai, e a resposta em texto fica.

A regra 14 permite um número que não vem de ferramenta: a nota que o próprio agente atribui
comparando candidatos que ele recuperou naquela rodada (aderência à vaga). É análise dele, não
contagem sobre a base — o que continua proibido é contar a base por cima do `find_in_resumes`. A
distinção existe porque o exemplo de recusa que estava na regra 9 ("não tenho número medido para
plotar") virou política: o modelo passou a recusar todo gráfico de avaliação própria, citando as
instruções na cara do usuário. Exemplo de *como* recusar vira *quando* recusar.

A reação é `jump_to="model"`, não recusa: quem errou foi o modelo, não quem perguntou, então a
resposta inventada é removida do histórico (`RemoveMessage`) e uma `HumanMessage` corretiva
marcada com `additional_kwargs["grounding_retry"]` entra no lugar, mandando ele buscar. Essa marca
é o freio do laço — ela vira o corte do turno, então na segunda falha o guardrail desiste e
descarta a resposta. `tests/test_grounding_guardrail.py` cobre o veredito chamando o hook direto e
a segunda volta montando um agente com modelo falso ensaiado; nenhum dos dois precisa de LLM.

O detector de nome (`person_mentions`) é regex de Title Case mais o blocklist `_NOT_A_PERSON`, e o
eval de recomendação usa a mesma função para conferir se todo nome citado existe no cadastro —
então falso positivo dele reprova um agente que não inventou nada. O blocklist é incompleto por
construção: nome de produto ou protocolo em Title Case ("Model Context Protocol") tem a forma de
nome de pessoa e só sai de lá por enumeração, e modelo maior escreve prosa mais rica e encontra
termo novo. Falso positivo novo se conserta acrescentando a palavra na lista; os casos
estruturais (conjunção "e" ligando dois nomes, hífen de termo composto) já estão cobertos em
`TestPersonMentions`.

Empregador é a exceção que não cabe no blocklist — currículo é feito de nome de empresa, e a lista
seria infinita. Esse decide pela posição: Title Case logo depois de `na`/`no`/`empresas como`/
`clientes como` é lugar de trabalho, e o vizinho seguinte numa enumeração ("Magazine Luiza e Banco
Inter") herda o veredito. `de`/`do`/`da` ficam fora de propósito: antecedem pessoa o tempo todo.

Os dois de ingestão moram em `_prepare` (não no router) porque POST e PUT passam pelos mesmos
motivos, e porque rodam antes da extração e do embedding. Injeção é regex e não LLM de propósito:
barreira de bloqueio precisa ser determinística. `tests/test_guardrails.py` varre os 32 PDFs de
`resumes_samples/` exigindo **zero** achado do detector — falso positivo em currículo legítimo
quebra a suíte.

### Ingestão e dados

```
PDF → pypdf → guardrails → chunks → embeddings → Postgres/pgvector
  ↘ extração (LLM structured output; regex de fallback p/ email e telefone) → candidate
  ↘ arquivo original → bucket S3 (antes da transação; removido se ela falhar)
```

- Tabelas: `candidates` (email = chave natural, único, aceita null), `documents`
  (`file_hash` único, status `ingested`/`pending_review`), `chunks` (`vector(1024)`, HNSW cosseno).
  `ON DELETE CASCADE` nos dois níveis.
- **O currículo é a fonte da verdade do cadastro**: reingerir sobrescreve nome/email/telefone,
  inclusive com nulo. Correção via `PUT /candidates/{id}` se perde numa nova ingestão.
- IDs de chunk determinísticos (`{document_id}-p{página}-c{índice}`) + upsert: reprocessar não
  duplica. Dedup por `file_hash` antes de qualquer trabalho.
- **Trocar `EMBEDDING_MODEL` exige migração nova**: a dimensão está na coluna, não só no `.env`.
- Nenhum `CREATE TABLE` em runtime — schema só muda por migração Alembic.

### Histórico de conversa

No Postgres, pelo checkpointer do LangGraph (`infra/checkpointer.py`), com `thread_id` igual ao
`session_id` gerado pelo cliente. Sobrevive ao restart e é compartilhado entre réplicas — em
memória do processo a conversa quebrava no segundo turno assim que existisse mais de um pod.
Sem isolamento entre sessões além do id.

- Cada turno envia **só a mensagem nova**; o LangGraph carrega o resto do checkpoint. Toda chamada
  ao agente precisa de `config={"configurable": {"thread_id": ...}}` — sem isso ele nem roda.
- O checkpointer grava a pergunta antes de existir resposta. Se o cliente desconectar ou o modelo
  cair no meio, `_rollback_turn` apaga por id o que o turno gravou; sem isso a thread fica com
  pergunta órfã e o turno seguinte alucina em cima dela.
- Pool próprio do psycopg3, independente do `QueuePool` da `db/engine.py`. Some
  `DB_POOL_MAX_SIZE + CHECKPOINTER_POOL_MAX_SIZE`, multiplique pelas réplicas, compare com o
  `max_connections` do Postgres.
- As tabelas vêm da migração `0003`, que executa o `setup()` da lib em vez de copiar o DDL — por
  isso `langgraph-checkpoint-postgres` está preso por `==` no `pyproject.toml`.

`POST /chat/stream` (SSE) é o único endpoint de conversa: webui e contract-tests passam por ele.
Evals e REPL chamam o agente direto (`agent.invoke` no Python, `AskAgentUseCase.execute` no Java),
sem HTTP. O endereçamento da thread mora no `services/chat_service.py`, não no router.

### resume-ai (versão Java)

Mesma API, mesmo banco, mesmo bucket; detalhes em `resume-ai/README.md`, que tem a árvore completa e a
seção **Convenções de pacote** (as regras abaixo, em forma portátil). Clean Architecture em quatro raízes:

- `core/` — `domain/` (só o modelo: records, `chat/`, `exception/`), `usecase/` (um caso de uso por classe
  `@Service`, separado por domínio), `gateway/` (uma interface por agregado para tudo que é externo),
  `agent/tools/` (as 4 tools), `service/` (etapa compartilhada entre use cases), `guardrail/`, `settings/`
  (config injetada no core), `support/` (`chunking/`, `text/`).
- `infra/` — `gateway/*GatewayImpl`, `repository/` (Spring Data, `unaccent` e `cosine_distance` do
  hibernate-vector; query dinâmica demais para `@Query` vira classe `@Repository` sem interface), `entity/`,
  `dto/*Dto` (resultado de query), `mapper/`, `support/` (helpers de SQL), `client/` (S3).
- `entrypoint/` — `controller/`, `exception/` (`ApiExceptionHandler`, único que traduz erro em status HTTP), `request/`,
  `response/`, `mapper/`, `sse/`.
- `config/` — todo `@Configuration`, inclusive o `ModelConfig` (factory dos modelos).

Controller → use case → gateway. **Nenhum use case chama outro, e tool também não** — a tool é o "use
case do agente" e chama gateway; etapa compartilhada vira classe em `core/service/`. Regra de negócio nova
vai em `core/usecase/`, nunca no controller nem no gateway. O `core` não importa JPA nem Micrometer; de
Spring AI, só `@Tool`/`@ToolParam` e o `ToolCallResultConverter` nas tools — exceção assumida de propósito:
abstrair exigiria schema JSON à mão e adaptador a mais para o mesmo comportamento. O laço de tool calling
é próprio (`AskAgentUseCase`), não advisor do `ChatClient`, para aplicar critério protegido → teto de
buscas → grounding na mesma ordem do Python.

**Mexeu num lado, mexa no outro** — estas peças são contrato entre as versões:

- `prompts/system_prompt.md` é **cópia** em `resume-ai/src/main/resources/prompts/`; o recuo de 4
  espaços é reaplicado no carregamento (`ChatModelGatewayImpl.indent`).
- Nome, descrição e texto de saída das 4 tools; `_NOT_A_PERSON` ↔ `PersonMentions.NOT_A_PERSON`;
  mensagens dos guardrails; formato do frame SSE e JSON snake_case com `null` explícito; 422 para
  request malformado.
- **Schema compartilhado**: coluna nova em `candidates`/`documents`/`chunks` exige migração Alembic
  **e** Flyway. As migrações Flyway são idempotentes (`IF NOT EXISTS`, mesmos nomes de constraint do
  SQLAlchemy, `baseline-version: 0`); as Alembic também (`if_not_exists=True` em tabela e índice), e
  revisão nova segue a mesma regra — o Java pode ter criado aquilo antes. A `V2` ainda grava
  `alembic_version='0002'` quando é o Java quem cria o schema (não edite: muda o checksum do Flyway),
  mas é atalho, não a garantia. `chat_messages` é só do Java; `checkpoint_*` só do
  Python — o histórico de conversa **não** é compartilhado entre as versões.
- `contract-tests/` é a verificação disso: mudou rota, JSON, status ou SSE, rode `npm test` contra as
  **duas** versões (`--python` e `--java`, ou uma delas em outra porta com `BASE_URL`).
- Chunking: `RecursiveCharacterTextSplitter` portado (teste-ouro contra o LangChain). pypdf descarta o
  glifo `•` que o PDFBox preserva — único motivo de chunk divergir para o mesmo PDF.

## Testes

`conftest.py` cria um banco descartável (`<POSTGRES_DB>_test`), roda as migrações nele e o derruba;
aborta a suíte se o alvo coincidir com o banco da aplicação. `storage.store`/`discard` são mockados
por fixture autouse — nenhum teste precisa de MinIO. Evals (`test_retrieval_eval.py`,
`test_agent_multiturn_eval.py`) ficam atrás do marcador `eval` porque custam tokens e não são
determinísticos; foi o eval multi-turno que descobriu o defeito de busca por nome.

Passou/falhou não separa modelos: um eval que passa pode ter passado só depois de o guardrail
de grounding barrar a primeira resposta. `tests/eval_metrics.py` (fixture autouse + hooks,
registrados pelo `conftest.py`) envolve o `agent.invoke` dos testes `eval` e conta por turno
ferramentas, intervenções do grounding (a `HumanMessage` com `grounding_retry` fica no
histórico), desistências e tokens; o resumo sai no fim do pytest e, com `EVAL_METRICS_PATH`,
cada turno vira uma linha JSON. Comparando modelos, intervenção do grounding num teste que
passou é o sinal a olhar.

`TestJobPostingToChart` é o fluxo do usuário de verdade: anúncio de vaga colado inteiro no primeiro
turno, "faça um gráfico de pizza da aderência de cada um" no segundo, mesma `thread_id`. Cobre o
que a pergunta curta de recomendação não alcança — item de lista sem pessoa nomeada (regra 6),
gráfico recusado (regras 12 e 14) e recusa citando as instruções (regra 9). Ele é o eval a rodar
depois de mexer no prompt, e reprova em torno de uma rodada em cinco por variação do modelo: rode
de novo antes de acusar regressão.

## Contexto de segurança

Demo local: **sem autenticação**, CORS `allow_origins=["*"]`, download por e-mail expõe o PDF
inteiro, credenciais padrão no `.env.example`. É intencional e está documentado no README. Os
guardrails cobrem **conteúdo**, não **acesso**. Não sugira expor esta stack fora de `localhost`.
