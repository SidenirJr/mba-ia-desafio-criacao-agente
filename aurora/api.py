"""API FastAPI do assistente (contrato do enunciado), com Runner + App explícitos."""
import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from google.adk.apps import App
from google.adk.events import Event
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from pydantic import BaseModel, ValidationError
from sqlalchemy import event

from . import config
from .agents import NOME_APP, criar_agente_raiz
from .confirmacoes import pendentes, resposta_confirmacao
from .store import Store, carregar_apartamentos

log = logging.getLogger("aurora")
USER_ID = "morador"  # o dono da sessão é o apartamento guardado no state, não este id


class NovaSessao(BaseModel):
    apartamento: str | int


class NovaMensagem(BaseModel):
    texto: str


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool


def criar_servico_sessoes(caminho: Path) -> DatabaseSessionService:
    """Sessões do ADK em SQLite (arquivo próprio), com WAL e espera por lock."""
    svc = DatabaseSessionService(
        f"sqlite+aiosqlite:///{caminho}", connect_args={"timeout": 30}
    )

    @event.listens_for(svc.db_engine.sync_engine, "connect")
    def _pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    return svc


def create_app(model: str | BaseLlm | None = None, data_dir: Path | None = None) -> FastAPI:
    """Fábrica da API. `model` permite injetar outro LLM (testes); o padrão é o Gemini."""
    pasta = Path(data_dir) if data_dir else config.pasta_dados()
    store = Store(pasta / "aurora.db")
    sessoes = criar_servico_sessoes(pasta / "sessoes.db")
    app_adk = App(name=NOME_APP, root_agent=criar_agente_raiz(store, model or config.modelo()))
    runner = Runner(app=app_adk, session_service=sessoes)
    apartamentos = carregar_apartamentos()

    async def encerrar():
        await runner.close()
        await sessoes.db_engine.dispose()

    @asynccontextmanager
    async def _vida(_):
        yield
        await encerrar()

    api = FastAPI(title="Assistente Residencial Aurora", lifespan=_vida)
    api.state.store = store
    api.state.encerrar = encerrar

    async def _sessao(session_id: str):
        sessao = await sessoes.get_session(app_name=NOME_APP, user_id=USER_ID, session_id=session_id)
        if sessao is None:
            raise HTTPException(404, "Sessão não encontrada")
        return sessao

    async def _corpo(request: Request, modelo):
        """Valida o corpo só depois de a sessão existir (sessão inexistente = 404 sempre)."""
        try:
            return modelo.model_validate(await request.json())
        except (ValidationError, ValueError) as e:
            raise HTTPException(422, f"Corpo inválido: {e}")

    async def _rodar(session_id: str, conteudo: types.Content) -> dict:
        textos = []
        try:
            async for ev in runner.run_async(user_id=USER_ID, session_id=session_id, new_message=conteudo):
                if ev.author != "user" and ev.is_final_response() and ev.content and ev.content.parts:
                    textos += [p.text for p in ev.content.parts if p.text and not p.thought]
        except Exception:  # falha do modelo (chave ausente, cota...) não derruba o servidor
            log.exception("falha ao executar o agente")
            raise HTTPException(502, "Falha ao consultar o modelo. Tente novamente.")
        sessao = await _sessao(session_id)
        return {"resposta": "\n".join(textos), "confirmacoes_pendentes": pendentes(sessao.events)}

    @api.post("/sessoes", status_code=201)
    async def criar_sessao(corpo: NovaSessao):
        apto = str(corpo.apartamento)
        if apto not in apartamentos:
            raise HTTPException(422, "Apartamento inexistente")
        sessao = await sessoes.create_session(
            app_name=NOME_APP,
            user_id=USER_ID,
            session_id=str(uuid.uuid4()),
            state={"apartamento": apto},  # única escrita do apartamento (Garantia 2)
        )
        return {"session_id": sessao.id}

    @api.post("/sessoes/{session_id}/mensagens")
    async def enviar_mensagem(session_id: str, request: Request):
        sessao = await _sessao(session_id)
        corpo = await _corpo(request, NovaMensagem)
        # Nova mensagem com confirmação ainda pendente: o Runner passaria a conversa a outro
        # agente, que não tem a tool pendente. As pendências antigas são negadas (nada executa).
        for p in pendentes(sessao.events):
            await sessoes.append_event(
                sessao,
                Event(author="user", invocation_id=f"e-{uuid.uuid4()}", content=resposta_confirmacao(p["id"], False)),
            )
        msg = types.Content(role="user", parts=[types.Part(text=corpo.texto)])
        return await _rodar(session_id, msg)

    @api.post("/sessoes/{session_id}/confirmacoes")
    async def responder_confirmacao(session_id: str, request: Request):
        sessao = await _sessao(session_id)
        corpo = await _corpo(request, RespostaConfirmacao)
        # só vale para pendência desta sessão; já respondida ou desconhecida -> 409
        if corpo.id not in {p["id"] for p in pendentes(sessao.events)}:
            raise HTTPException(409, "Não existe confirmação pendente com esse id nesta sessão")
        return await _rodar(session_id, resposta_confirmacao(corpo.id, corpo.confirmado))

    @api.get("/sessoes/{session_id}/eventos")
    async def eventos(session_id: str):
        sessao = await _sessao(session_id)
        return [e.model_dump(mode="json") for e in sessao.events]

    @api.get("/apartamentos/{apto}/reservas")
    async def reservas(apto: str):
        return await asyncio.to_thread(store.listar_reservas, apto)

    @api.get("/apartamentos/{apto}/visitantes")
    async def visitantes(apto: str):
        return await asyncio.to_thread(store.listar_visitantes, apto)

    return api
