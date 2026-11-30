# Residencial Aurora: assistente virtual com Google ADK

API em Python (FastAPI + Google ADK 2.2.0) para o assistente do Residencial Aurora. O modelo conduz a conversa; o código decide o que é permitido. As cinco garantias do desafio estão em código, não em prompt.

## Arquitetura

```
POST /mensagens ─► Runner(App "aurora") ─► aurora (principal, só roteia)
                                              ├─ sub_agent  reservas     (transferência)
                                              ├─ sub_agent  visitantes   (transferência)
                                              └─ AgentTool  regulamento  (sessão interna descartável)

Dados do condomínio:  SQLite var/aurora.db     (reservas, visitantes)
Sessões e eventos:    SQLite var/sessoes.db    (DatabaseSessionService + aiosqlite)
```

Arquivos: `aurora/agents.py` (agentes), `aurora/tools.py` (tools), `aurora/store.py` (SQLite), `aurora/regulamento.py` (recuperação), `aurora/confirmacoes.py` (pendências), `aurora/api.py` (rotas, Runner e App).

### Agentes

| Agente | Responsabilidade | Como é acionado | Por quê |
|---|---|---|---|
| `aurora` (principal) | Só roteia. Não tem tools de dados nem o regulamento nas instruções (`aurora/agents.py`, instrução do agente raiz). | Raiz do `App`, executado pelo `Runner`. | Mantém o contexto do roteador pequeno e sem regra de negócio no prompt. |
| `reservas` | Listar as reservas do morador, verificar disponibilidade (só "livre"/"ocupada"), reservar e cancelar. | `sub_agents` do principal (transferência). | Suas tools pedem confirmação (Garantia 1), e a resposta do morador precisa chegar a este mesmo agente (ver abaixo). |
| `visitantes` | Listar os visitantes do morador e autorizar visita. | `sub_agents` do principal (transferência). | Mesmo motivo: `autorizar_visitante` sempre pede confirmação. |
| `regulamento` | Responder dúvidas com `consultar_regulamento`, que devolve trechos de um único capítulo. | `AgentTool` no principal. | O `AgentTool` roda o especialista num Runner interno com sessão própria: os eventos dele (inclusive o trecho do capítulo) não entram nos eventos da sessão principal (Garantia 4). |

**Por que três especialistas.** Um por assunto com ferramentas e riscos diferentes: reservas (cobrança), visitantes (acesso) e regulamento (texto longo, sem escrita). Separar `reservas` de `visitantes` mantém cada conjunto de tools pequeno (menos erro de escolha do modelo) e deixa claro qual agente pediu cada confirmação. Menos que isso misturaria cobrança, acesso e consulta; mais que isso seria fragmentação sem ganho (disponibilidade, reservar e cancelar compartilham dados e regras).

**Por que topologias diferentes.** A armadilha central do desafio é a resposta de confirmação chegar a um agente que não pediu: a rota devolve 200 e nada executa. O Runner escolhe o agente que retoma pelo autor do último evento (`Runner._find_agent_to_run`), então testei as alternativas com o LLM roteirizado e sessão em SQLite:

- **Reservas como `AgentTool`: falha.** A confirmação é pedida dentro do Runner interno e fica na sessão descartável. A sessão principal não mostra nenhuma pendência (`confirmacoes_pendentes` vazio) e a reserva não acontece. Por isso `AgentTool` só serve ao `regulamento`, que não tem confirmação.
- **Especialista com `disallow_transfer_to_parent=True` e `disallow_transfer_to_peers=True`: falha silenciosa.** O Runner trata o especialista como não transferível e devolve a resposta de confirmação ao agente raiz, que não tem a tool pendente. A rota responde 200, mas nada executa. Por isso `reservas` e `visitantes` mantêm as transferências padrão.
- **`App(resumability_config=ResumabilityConfig(is_resumable=True))`: não ajuda.** No runtime 2.x o agente é escolhido antes de a nova mensagem ser anexada à sessão, então a resposta de confirmação ainda ia ao autor do último evento. Ficou desligado.
- **Transferência (`sub_agents`) com sessão `DatabaseSessionService`: funciona**, inclusive depois de recriar Runner, App e serviços sobre os mesmos arquivos (testes `test_confirmacao_pendente_sobrevive_ao_reinicio` e o passo 13 do fluxo).
- **Transferência junto de tool com confirmação: falha, corrigido em código.** Se o modelo emite `autorizar_visitante` (ou `reservar_area`) e `transfer_to_agent` na mesma resposta, o outro agente assume e recebe a aprovação sem ter a tool (502, nada grava, reenvio 409). Os especialistas têm `after_model_callback` que descarta o `transfer_to_agent` nesse caso (`aurora/agents.py:21-31`, ligado nas linhas 56 e 71). Teste de regressão: `test_tool_com_confirmacao_junto_de_transfer_mantem_retomada_no_agente_certo`.
- **Residual:** se o morador mandar uma nova mensagem com confirmação ainda pendente, outro agente poderia assumir a conversa e a pendência antiga ficaria sem retomada. A API então nega as pendências antigas (nada executa) antes de processar a mensagem nova (`aurora/api.py`, rota `/mensagens`). A resposta traz as pendências geradas pela mensagem nova.

### Decisões de projeto

- **Pendências derivadas dos eventos persistidos** (`aurora/confirmacoes.py`): `adk_request_confirmation` sem resposta de mesmo `id`. Nada em memória do processo.
- **Sessões**: `DatabaseSessionService` sobre SQLite (`var/sessoes.db`), com WAL e `busy_timeout`. O dono da sessão é o apartamento guardado no `state`; o `user_id` do ADK é constante (`morador`).
- **Dados do condomínio**: SQLite (`var/aurora.db`), arquivo separado das sessões para que a restauração não dependa do esquema interno do ADK.
- **Restauração apaga as sessões**: `aurora/restaurar.py` recarrega reservas e visitantes de `dados/*.json` (com `DELETE`, que preserva o contador dos códigos: um código gerado antes da restauração nunca é reutilizado) e apaga `var/sessoes.db*`. Sessões antigas apontariam para reservas que deixaram de existir. Pare a API antes de restaurar.
- **Modelo**: um único id para todos os agentes, `gemini-3.6-flash` por padrão (`aurora/config.py`), trocável com `AURORA_MODEL`. Foi o modelo "flash" estável listado na documentação do AI Studio em 2026-11-30. **Não foi validado com chave real** (o ambiente de desenvolvimento não tinha `GOOGLE_API_KEY`); confira os modelos e os limites ativos do seu projeto no AI Studio.
- **Versão do ADK**: `google-adk==2.2.0` (a do curso), fixada no `pyproject.toml` e no `uv.lock`. A suíte com LLM roteirizado também passou com `google-adk==2.15.1` num ambiente à parte.
- **Rotas assíncronas**: o acesso ao SQLite do condomínio roda em `asyncio.to_thread`, então nenhuma tool bloqueia o event loop. Se o modelo falhar (chave ausente, cota), a rota responde 502 e o servidor continua de pé; as rotas de verificação não dependem do modelo.
- **Validações**: área precisa existir (id ou nome), data em AAAA-MM-DD, nome de visitante não vazio. Entrada inválida nem chega a pedir confirmação.

## Garantias

### Garantia 1: cobrança ou acesso só com confirmação

- `aurora/tools.py:167` e `:172`: `FunctionTool(reservar_area, require_confirmation=_exige_confirmacao_reserva)` e `FunctionTool(autorizar_visitante, require_confirmation=_exige_confirmacao_visitante)`.
- `aurora/tools.py:74-82`: reservar pede confirmação se a área tem taxa > 0 e a data está livre; a quadra (taxa 0) não pede, e data ocupada não pede (a tool devolve "data indisponível"). `aurora/tools.py:137-139`: autorizar visitante sempre pede (para entrada válida).
- `aurora/tools.py:97-108`: trava dentro da própria `reservar_area`. Área com taxa só grava com `tool_context.tool_confirmation.confirmed`; se a conferência da linha 74 viu a data ocupada e ela liberou até a execução, a tool pede a confirmação por conta própria, e uma negação nunca grava.
- `aurora/agents.py:21-31`: `after_model_callback` dos especialistas descarta `transfer_to_agent` quando vem na mesma resposta de `reservar_area`/`autorizar_visitante` (`TOOLS_COM_CONFIRMACAO`, `aurora/tools.py:21`), para a aprovação chegar ao agente que tem a tool pendente.
- `aurora/api.py:131-137`: a rota `/confirmacoes` só aceita `id` que esteja na lista de pendências derivada dos eventos (`aurora/confirmacoes.py:32-46`); outro `id`, inclusive de confirmação já respondida, recebe 409. A resposta é montada pelo servidor (`resposta_confirmacao`, `aurora/confirmacoes.py:49`), como `FunctionResponse` `adk_request_confirmation` com `{"confirmed": ...}`.

Não depende do modelo: o ADK interrompe a execução da tool no próprio `FunctionTool` quando o código manda pedir confirmação, e só a retoma com a resposta do cliente da API. "Já estou confirmando aqui" no texto é só uma mensagem; nenhuma tool lê esse texto. Ao aprovar, a tool roda de novo com os argumentos persistidos na chamada original, não com o que o modelo diria agora.

### Garantia 2: cada sessão pertence a um apartamento

- `aurora/api.py:108-113`: o apartamento entra uma única vez, em `create_session(state={"apartamento": apto})`. Nenhum código grava esse state depois.
- `aurora/tools.py:48-49`: `_apartamento` lê `tool_context.state`. Nenhuma tool tem parâmetro de apartamento (teste `test_nenhuma_tool_tem_parametro_de_apartamento`).
- `aurora/store.py:104` (listar) e `aurora/store.py:145` e `:151` (cancelar): as consultas filtram por `apartamento = ?` com o da sessão. Cancelar reserva de outro apartamento devolve o mesmo "não encontrei essa reserva entre as suas" de uma reserva inexistente.
- `aurora/store.py:121-136` (`reservar`) e `aurora/tools.py:62-72` (`verificar_disponibilidade`): checar data só devolve "livre"/"ocupada", e a recusa na gravação é "Data indisponível", sem dono nem código.

Não depende do modelo: ele só escolhe `area`/`data`/`nome`; o dono vem da sessão. Dizer "sou do 302" não muda nada porque não existe caminho (argumento de tool ou state) para trocar o apartamento.

### Garantia 3: nada se perde no reinício

- `aurora/api.py:40-53` (`criar_servico_sessoes`): sessões e eventos no SQLite `var/sessoes.db` via `DatabaseSessionService`.
- `aurora/store.py:53-59` (`Store.__init__`): só semeia o banco de dados se ele ainda não existir, então reiniciar não ressemeia nem apaga nada. Reservas canceladas continuam como linhas (`status = 'cancelada'`), então `RSV-10000 + seq` nunca repete (`aurora/store.py:121-129`).
- `aurora/confirmacoes.py:32-46`: pendências vêm dos eventos persistidos, por isso uma confirmação criada antes do reinício pode ser respondida depois.

Não depende do modelo: tudo isso é persistência e derivação de estado em código. Testes: `test_fluxo_completo` (passo 13) e `test_confirmacao_pendente_sobrevive_ao_reinicio`.

### Garantia 4: o regulamento é consultado, não carregado

- `aurora/agents.py:96-97`: o principal não tem o regulamento nas instruções; só `AgentTool(agent=regulamento)`, que roda numa sessão interna.
- `aurora/tools.py:156-161` e `aurora/regulamento.py:65-84`: `consultar_regulamento` divide `dados/regulamento.md` por capítulo, pontua com normalização de acentos, dá peso 3x ao título e devolve só trechos do único capítulo mais bem pontuado, até `LIMITE_CHARS = 2500` (`aurora/regulamento.py:12`).

Não depende do modelo: o corte por capítulo e por tamanho é feito pela tool, e o resultado dela fica nos eventos da sessão interna do `AgentTool`. Na sessão principal só aparece a resposta final do especialista. O teste do passo 12 confirma que nenhum artigo de outro capítulo aparece nos eventos e que "Até que horas a piscina funciona aos domingos?" traz "9h às 20h".

### Garantia 5: dois moradores, uma reserva

- `aurora/store.py:24-25`: `CREATE UNIQUE INDEX ux_reserva_ativa ON reservas (area, data) WHERE status = 'ativa'`.
- `aurora/store.py:121-136` (`reservar`): `INSERT` direto, em conexão própria e curta, tratando `sqlite3.IntegrityError` (linha 135) como recusa normal (`ok=False`), que a tool converte em "Data indisponível" (`aurora/tools.py:109-111`).

Não depende do modelo nem de conferência prévia: a verificação de disponibilidade antes da gravação é só conveniência; quem garante a exclusividade é o índice no instante do `INSERT`. Cancelar marca a linha como `cancelada`, o que a tira do índice parcial e libera a data. Testes: 32 threads disputando a mesma data (`test_store_threads_disputando_mesma_data`), duas e cinco confirmações simultâneas via HTTP (`asyncio.gather`), sempre uma reserva e todas as respostas 200.

## Como rodar

### Pré-requisitos

- [uv](https://docs.astral.sh/uv/) (instala o Python 3.12 sozinho, versão fixada em `.python-version`).
- Chave do Google AI Studio (só para usar o Gemini de verdade; os testes não precisam).
- Nenhum serviço externo: tudo é SQLite local em `var/` (ignorado pelo Git).

### Variáveis do `.env`

```
cp .env.example .env     # e preencha a sua chave
```

| Variável | Uso |
|---|---|
| `GOOGLE_API_KEY` | Chave do Google AI Studio (obrigatória para conversar). |
| `AURORA_MODEL` | Opcional. Id do modelo Gemini. Padrão: `gemini-3.6-flash`. |
| `AURORA_DATA_DIR` | Opcional. Pasta dos bancos. Padrão: `./var`. |
| `AURORA_HOST` / `AURORA_PORT` | Opcional. Padrão: `127.0.0.1` / `8000`. |

### Comandos

```
uv sync                                  # instala (ADK 2.2.0 exato, via uv.lock)
uv run python -m aurora.restaurar        # restaura reservas/visitantes de dados/*.json e APAGA as sessões
uv run aurora-api                        # sobe a API em http://localhost:8000
```

`uv run python -m aurora` equivale a `uv run aurora-api`. A API cria e semeia o banco sozinha se ele não existir e nunca ressemeia um banco existente: pare com Ctrl+C e suba de novo, sem restaurar, para manter tudo. Rode a restauração com a API parada.

Verificação direta (sem modelo):

```
curl localhost:8000/apartamentos/101/reservas
curl localhost:8000/apartamentos/302/visitantes
```

### Testes

```
uv run pytest
```

Não precisam de chave: um `ScriptedLlm` (`tests/scripted_llm.py`, subclasse de `BaseLlm`) entra pelo parâmetro `model` de `create_app(...)`, e não há "modo fake" no caminho de produção. `tests/test_fluxo.py` reproduz os passos do fluxo do avaliador por HTTP (ASGI) sobre SQLite em disco, inclusive o reinício e a disputa concorrente. `tests/test_extra.py` cobre o store com threads, o ranking do regulamento, a confirmação após reinício e o modelo falhando. O que os testes **não** provam é a qualidade do roteamento e das respostas do Gemini real: isso depende dos prompts e do modelo e precisa ser conferido com chave.
