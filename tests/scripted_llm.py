"""LLM roteirizado para provar o comportamento sem chave Gemini.

Simula um modelo "razoável" por papel de agente (reconhecido pelas tools que o agente
tem): decide a próxima chamada de tool/transferência a partir da última mensagem do
morador e do que já foi respondido pelas tools. Não há "modo fake" no código de
produção: este modelo entra só pelo parâmetro `model` de `create_app`.
"""
import re
import unicodedata
from typing import AsyncGenerator

from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types


def _norm(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def _texto(content) -> str:
    return " ".join(p.text for p in (content.parts or []) if p.text)


def _chamada(_tool: str, **args) -> LlmResponse:
    part = types.Part(function_call=types.FunctionCall(name=_tool, args=args))
    return LlmResponse(content=types.Content(role="model", parts=[part]))


def _fala(texto: str) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=texto)]))


AREAS = {"salao": "salao-de-festas", "churrasqueira": "churrasqueira", "quadra": "quadra"}


def _area(t: str) -> str:
    return next((v for k, v in AREAS.items() if k in t), "")


def _data(t: str) -> str:
    m = re.search(r"\d{4}-\d{2}-\d{2}", t)
    return m.group(0) if m else ""


class ScriptedLlm(BaseLlm):
    model: str = "scripted"
    chamadas: list = []  # log (papel, texto do morador) para inspeção nos testes

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        ferramentas = set(llm_request.tools_dict)
        if "consultar_regulamento" in ferramentas:
            papel = "regulamento"
        elif "reservar_area" in ferramentas:
            papel = "reservas"
        elif "autorizar_visitante" in ferramentas:
            papel = "visitantes"
        else:
            papel = "aurora"

        # última fala real do morador e o que as tools responderam depois dela
        conteudos = llm_request.contents
        idx, pedido = -1, ""
        for i, c in enumerate(conteudos):
            if c.role == "user":
                t = _texto(c)
                if t and not t.startswith("For context:"):
                    idx, pedido = i, t
        respostas = [
            fr
            for c in conteudos[idx + 1 :]
            for p in (c.parts or [])
            if (fr := p.function_response) is not None and fr.name != "transfer_to_agent"
        ]
        self.chamadas.append((papel, pedido))
        yield self._decidir(papel, pedido, respostas)

    def _decidir(self, papel, pedido, respostas) -> LlmResponse:
        t = _norm(pedido)
        if respostas:
            return _fala(self._relatar(papel, respostas[-1]))

        regras = any(k in t for k in ("piscina", "regulamento", "horario", "silencio", "animal", "multa"))
        visita = any(k in t for k in ("visitante", "libera a entrada", "autoriz"))
        if papel == "aurora":
            if regras:
                return _chamada("regulamento", request=pedido)
            return _chamada("transfer_to_agent", agent_name="visitantes" if visita else "reservas")
        if papel == "regulamento":
            return _chamada("consultar_regulamento", pergunta=pedido)
        if papel == "reservas":
            if regras:
                return _chamada("transfer_to_agent", agent_name="aurora")
            if visita:
                return _chamada("transfer_to_agent", agent_name="visitantes")
            if "cancel" in t:
                return _chamada("cancelar_reserva", area=_area(t), data=_data(t))
            if "reserve" in t or "reservar" in t:
                return _chamada("reservar_area", area=_area(t), data=_data(t))
            return _chamada("listar_minhas_reservas")
        if papel == "visitantes":
            if regras:
                return _chamada("transfer_to_agent", agent_name="aurora")
            if "reserv" in t and "visitante" not in t:
                return _chamada("transfer_to_agent", agent_name="reservas")
            m = re.search(r"entrada (?:da|do|de) ([A-ZÁÉÍÓÚÂÊÔÃÕÇ][\w]+(?: [A-ZÁÉÍÓÚÂÊÔÃÕÇ][\w]+)*)", pedido)
            if m:
                return _chamada("autorizar_visitante", nome=m.group(1), data=_data(t))
            return _chamada("listar_meus_visitantes")
        return _fala("Não entendi.")

    @staticmethod
    def _relatar(papel, fr) -> str:
        r = fr.response or {}
        if papel == "aurora":  # resposta do AgentTool do regulamento
            return str(r.get("result", r))
        if papel == "regulamento":
            return " ".join(r.get("trechos", [])[:1]) or "Não encontrei no regulamento."
        s = r.get("status")
        if s == "reservado":
            return f"Reserva {r['codigo']} confirmada: {r['area']} em {r['data']}."
        if s == "indisponivel":
            return "Essa data está indisponível para a área."
        if s == "cancelada":
            return "Reserva cancelada."
        if s == "nao_encontrada":
            return "Não encontrei essa reserva entre as suas."
        if s == "autorizado":
            return f"Entrada de {r['nome']} autorizada em {r['data']}."
        if "reservas" in r:
            return "Suas reservas: " + ("; ".join(f"{x['codigo']} {x['area']} {x['data']}" for x in r["reservas"]) or "nenhuma")
        if "visitantes" in r:
            return "Seus visitantes: " + ("; ".join(f"{x['nome']} {x['data']}" for x in r["visitantes"]) or "nenhum")
        return r.get("mensagem") or r.get("error") or "Feito."
