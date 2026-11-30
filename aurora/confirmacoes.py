"""Confirmações pendentes, derivadas dos eventos PERSISTIDOS da sessão.

Uma pendência é um function_call `adk_request_confirmation` sem function_response de
mesmo id. Nada fica em memória do processo, então sobrevive a reinício (Garantia 3).
"""
from google.genai import types

NOME_CONFIRMACAO = "adk_request_confirmation"


def _descrever(chamada: dict) -> tuple[str, dict]:
    from .tools import AREAS, resolver_area

    nome, args = chamada.get("name"), chamada.get("args") or {}
    if nome == "reservar_area":
        area_id = resolver_area(args.get("area", "")) or args.get("area", "")
        area = AREAS.get(area_id)
        taxa = f" (taxa de R$ {area['taxa']:.2f})".replace(".", ",") if area else ""
        rotulo = area["nome"] if area else area_id
        return (
            f"Reservar {rotulo} em {args.get('data')}{taxa}",
            {"area": area_id, "data": args.get("data")},
        )
    if nome == "autorizar_visitante":
        return (
            f"Autorizar a entrada de {args.get('nome')} em {args.get('data')}",
            {"nome": args.get("nome"), "data": args.get("data")},
        )
    return f"Executar {nome}", dict(args)


def pendentes(eventos) -> list[dict]:
    respondidas = {
        fr.id
        for e in eventos
        for fr in e.get_function_responses()
        if fr.name == NOME_CONFIRMACAO
    }
    saida = []
    for e in eventos:
        for fc in e.get_function_calls():
            if fc.name != NOME_CONFIRMACAO or fc.id in respondidas:
                continue
            acao, detalhes = _descrever((fc.args or {}).get("originalFunctionCall") or {})
            saida.append({"id": fc.id, "acao": acao, "detalhes": detalhes})
    return saida


def resposta_confirmacao(id_: str, confirmado: bool) -> types.Content:
    """Mensagem de sistema (não texto do morador) que retoma a tool pendente."""
    return types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=id_, name=NOME_CONFIRMACAO, response={"confirmed": confirmado}
                )
            )
        ],
    )
