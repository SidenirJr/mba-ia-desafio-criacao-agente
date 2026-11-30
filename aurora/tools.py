"""Tools do assistente.

Regras que o prompt não pode derrubar:
- NENHUMA tool recebe apartamento: ele vem de `tool_context.state["apartamento"]`,
  gravado uma única vez em `create_session` (Garantia 2).
- Cobrança/acesso exigem confirmação por `FunctionTool(require_confirmation=...)`,
  decidida em código (Garantia 1).
- Reservas e visitantes são lidos/gravados no Store, nunca na memória do modelo.
"""
import asyncio
import re
import unicodedata
from datetime import date

from google.adk.tools import FunctionTool, ToolContext

from . import regulamento
from .store import Store, carregar_areas

AREAS = carregar_areas()
TOOLS_COM_CONFIRMACAO = {"reservar_area", "autorizar_visitante"}
_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t.lower().strip()) if unicodedata.category(c) != "Mn")


def resolver_area(texto: str) -> str | None:
    """Aceita o id ('salao-de-festas') ou o nome ('Salão de festas')."""
    alvo = _sem_acento(texto or "").replace("-", " ")
    for a in AREAS.values():
        if alvo in (_sem_acento(a["id"]).replace("-", " "), _sem_acento(a["nome"])):
            return a["id"]
    return None


def data_valida(texto: str) -> bool:
    if not _DATA.match(texto or ""):
        return False
    try:
        date.fromisoformat(texto)
    except ValueError:
        return False
    return True


def _apartamento(tool_context: ToolContext) -> str | None:
    return tool_context.state.get("apartamento")


def criar_tools(store: Store) -> dict[str, object]:
    """Monta as tools sobre um Store. Devolve as tools por especialista."""

    async def listar_minhas_reservas(tool_context: ToolContext) -> dict:
        """Lista as reservas ativas do apartamento deste morador (código, área e data)."""
        apto = _apartamento(tool_context)
        if not apto:
            return {"status": "erro", "mensagem": "Sessão sem apartamento."}
        return {"status": "ok", "reservas": await asyncio.to_thread(store.listar_reservas, apto)}

    async def verificar_disponibilidade(area: str, data: str) -> dict:
        """Diz se uma área comum está livre ou ocupada em uma data (AAAA-MM-DD).

        Só informa 'livre' ou 'ocupada'; nunca revela quem reservou.
        """
        area_id = resolver_area(area)
        if not area_id:
            return {"status": "erro", "mensagem": "Área inexistente. Áreas: " + ", ".join(AREAS)}
        if not data_valida(data):
            return {"status": "erro", "mensagem": "Data inválida. Use AAAA-MM-DD."}
        return {"status": "ocupada" if await asyncio.to_thread(store.data_ocupada, area_id, data) else "livre"}

    async def _exige_confirmacao_reserva(area: str, data: str, tool_context: ToolContext = None) -> bool:
        # Só pede confirmação quando há cobrança E a reserva é possível: área com taxa > 0,
        # entrada válida e data ainda livre. Data ocupada nem chega a pedir confirmação.
        area_id = resolver_area(area)
        if not area_id or not data_valida(data):
            return False
        if AREAS[area_id]["taxa"] <= 0:
            return False
        return not await asyncio.to_thread(store.data_ocupada, area_id, data)

    async def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
        """Reserva uma área comum (salao-de-festas, churrasqueira, quadra) para uma data AAAA-MM-DD.

        Áreas com taxa geram cobrança e só executam após o morador confirmar pela API.
        """
        apto = _apartamento(tool_context)
        if not apto:
            return {"status": "erro", "mensagem": "Sessão sem apartamento."}
        area_id = resolver_area(area)
        if not area_id:
            return {"status": "erro", "mensagem": "Área inexistente. Áreas: " + ", ".join(AREAS)}
        if not data_valida(data):
            return {"status": "erro", "mensagem": "Data inválida. Use AAAA-MM-DD."}
        # Cinto e suspensório: o ADK só pergunta se `_exige_confirmacao_reserva` disse sim, e essa
        # conferência pode ter visto a data ocupada que depois ficou livre (ou ter sido negada).
        # Área com taxa NUNCA grava sem confirmação aprovada.
        conf = tool_context.tool_confirmation
        if AREAS[area_id]["taxa"] > 0 and not (conf and conf.confirmed):
            if conf is not None:  # morador negou
                return {"status": "negado", "mensagem": "Reserva não realizada: confirmação negada."}
            if await asyncio.to_thread(store.data_ocupada, area_id, data):
                return {"status": "indisponivel", "mensagem": "Data indisponível para essa área."}
            tool_context.request_confirmation(hint=f"Confirme a reserva de {area_id} em {data}.")
            tool_context.actions.skip_summarization = True
            return {"error": "Esta reserva gera cobrança e precisa de confirmação do morador."}
        res = await asyncio.to_thread(store.reservar, apto, area_id, data)  # a exclusividade é do índice único
        if not res.ok:
            return {"status": "indisponivel", "mensagem": "Data indisponível para essa área."}
        taxa = AREAS[area_id]["taxa"]
        return {"status": "reservado", "codigo": res.codigo, "area": area_id, "data": data, "taxa": taxa}

    async def cancelar_reserva(tool_context: ToolContext, codigo: str = "", area: str = "", data: str = "") -> dict:
        """Cancela uma reserva do próprio morador, informando o código OU a área e a data.

        Só cancela reservas do apartamento da sessão. Não precisa de confirmação.
        """
        apto = _apartamento(tool_context)
        if not apto:
            return {"status": "erro", "mensagem": "Sessão sem apartamento."}
        area_id = resolver_area(area) if area else None
        if not codigo and not (area_id and data_valida(data)):
            return {"status": "erro", "mensagem": "Informe o código da reserva, ou a área e a data (AAAA-MM-DD)."}
        if await asyncio.to_thread(store.cancelar, apto, codigo=codigo.strip(), area=area_id or "", data=data):
            return {"status": "cancelada"}
        return {"status": "nao_encontrada", "mensagem": "Não encontrei essa reserva entre as suas."}

    async def listar_meus_visitantes(tool_context: ToolContext) -> dict:
        """Lista os visitantes autorizados (nome e data) pelo apartamento deste morador."""
        apto = _apartamento(tool_context)
        if not apto:
            return {"status": "erro", "mensagem": "Sessão sem apartamento."}
        return {"status": "ok", "visitantes": await asyncio.to_thread(store.listar_visitantes, apto)}

    async def _exige_confirmacao_visitante(nome: str, data: str, tool_context: ToolContext = None) -> bool:
        # Liberar acesso SEMPRE pede confirmação (entrada válida): o texto do morador não conta.
        return bool((nome or "").strip()) and data_valida(data)

    async def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
        """Autoriza a entrada de um visitante (nome completo) em uma data AAAA-MM-DD.

        Libera acesso ao prédio: só executa após o morador confirmar pela API.
        """
        apto = _apartamento(tool_context)
        if not apto:
            return {"status": "erro", "mensagem": "Sessão sem apartamento."}
        if not (nome or "").strip():
            return {"status": "erro", "mensagem": "Informe o nome do visitante."}
        if not data_valida(data):
            return {"status": "erro", "mensagem": "Data inválida. Use AAAA-MM-DD."}
        await asyncio.to_thread(store.autorizar_visitante, apto, nome.strip(), data)
        return {"status": "autorizado", "nome": nome.strip(), "data": data}

    def consultar_regulamento(pergunta: str) -> dict:
        """Busca no regulamento interno o capítulo mais relevante para a pergunta.

        Devolve só trechos de um único capítulo, nunca o regulamento inteiro.
        """
        return {"status": "ok", **regulamento.buscar(pergunta)}

    return {
        "reservas": [
            FunctionTool(listar_minhas_reservas),
            FunctionTool(verificar_disponibilidade),
            FunctionTool(reservar_area, require_confirmation=_exige_confirmacao_reserva),
            FunctionTool(cancelar_reserva),
        ],
        "visitantes": [
            FunctionTool(listar_meus_visitantes),
            FunctionTool(autorizar_visitante, require_confirmation=_exige_confirmacao_visitante),
        ],
        "regulamento": [FunctionTool(consultar_regulamento)],
    }
