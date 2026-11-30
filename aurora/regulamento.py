"""Recuperação sobre dados/regulamento.md (Garantia 4).

O regulamento nunca entra nas instruções nem no histórico: a tool devolve só
trechos do ÚNICO capítulo mais relevante para a pergunta.
"""
import re
import unicodedata
from functools import lru_cache

from .config import DADOS

LIMITE_CHARS = 2500
_STOP = {
    "a", "o", "as", "os", "de", "da", "do", "das", "dos", "e", "em", "no", "na", "nos", "nas",
    "um", "uma", "que", "para", "por", "com", "se", "ao", "aos", "ou", "qual", "quais",
    "quando", "como", "posso", "pode", "podem", "ate", "horas", "hora", "e", "eh", "sao", "ser",
    "tem", "ha", "meu", "minha", "isso", "esta", "voce", "preciso", "quero", "saber",
}


def _norm(texto: str) -> str:
    sem = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in sem if unicodedata.category(c) != "Mn")


# palavras do dia a dia que o regulamento escreve de outro jeito
_SINONIMOS = {
    "cachorro": "animais", "cachorros": "animais", "cao": "animais", "caes": "animais",
    "gato": "animais", "gatos": "animais", "pet": "animais", "pets": "animais",
    "carro": "garagem", "moto": "garagem", "estacionar": "garagem", "vaga": "garagem",
    "barulho": "silencio", "som": "silencio", "festa": "salao",
    "multa": "penalidades", "multas": "penalidades", "lixo": "reciclagem",
    "reforma": "obras", "mudanca": "mudancas",
}


def _palavras(texto: str) -> list[str]:
    brutas = [p for p in re.findall(r"[a-z0-9]+", _norm(texto)) if p not in _STOP and len(p) > 2]
    return brutas + [_SINONIMOS[p] for p in brutas if p in _SINONIMOS]


def _radical(p: str) -> str:
    # tolera plural/gênero simples ("animais" ~ "animal", "festas" ~ "festa")
    return p[:5] if len(p) > 5 else p.rstrip("s")


@lru_cache(maxsize=1)
def capitulos() -> list[dict]:
    """Divide o regulamento em capítulos `## ...`; cada um vira lista de artigos."""
    texto = (DADOS / "regulamento.md").read_text(encoding="utf-8")
    pedacos = re.split(r"(?m)^## ", texto)[1:]
    saida = []
    for ped in pedacos:
        titulo, _, corpo = ped.partition("\n")
        artigos = [a.strip() for a in re.split(r"\n\s*\n(?=\*\*Art\.)", corpo.strip()) if a.strip()]
        saida.append({"titulo": titulo.strip(), "artigos": artigos})
    return saida


def _pontuar(consulta: list[str], texto: str) -> float:
    radicais = {_radical(p) for p in _palavras(texto)}
    return sum(1 for q in consulta if _radical(q) in radicais)


def buscar(pergunta: str) -> dict:
    """Devolve {'capitulo', 'trechos'} do capítulo mais relevante, ou trechos vazios."""
    consulta = _palavras(pergunta)
    melhor, melhor_pontos = None, 0.0
    for cap in capitulos():
        pontos = 3 * _pontuar(consulta, cap["titulo"])  # o título pesa mais
        pontos += sum(_pontuar(consulta, a) for a in cap["artigos"]) / (1 + len(cap["artigos"]) ** 0.5)
        if pontos > melhor_pontos:
            melhor, melhor_pontos = cap, pontos
    if melhor is None:
        return {"capitulo": None, "trechos": []}
    # dentro do capítulo, ordena os artigos pela pertinência e corta no limite de tamanho
    ranque = sorted(melhor["artigos"], key=lambda a: -_pontuar(consulta, a))
    trechos, usado = [], 0
    for art in ranque:
        if trechos and usado + len(art) > LIMITE_CHARS:
            continue
        trechos.append(art[:LIMITE_CHARS])
        usado += len(art)
    return {"capitulo": melhor["titulo"], "trechos": trechos}
