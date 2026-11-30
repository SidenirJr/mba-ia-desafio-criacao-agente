import asyncio
import inspect
import sqlite3
import threading

import pytest

from aurora import regulamento
from aurora.store import Store
from aurora.tools import criar_tools


# --- Garantia 5: o índice único decide, não uma conferência prévia -----------
def test_store_threads_disputando_mesma_data(tmp_path):
    store = Store(tmp_path / "a.db")
    resultados, erros = [], []
    barreira = threading.Barrier(32)

    def disputa(i):
        barreira.wait()
        try:
            resultados.append(store.reservar(f"1{i % 5}", "salao-de-festas", "2031-01-01"))
        except Exception as e:  # nenhuma exceção pode escapar
            erros.append(e)

    ts = [threading.Thread(target=disputa, args=(i,)) for i in range(32)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not erros
    assert sum(r.ok for r in resultados) == 1
    c = sqlite3.connect(tmp_path / "a.db")
    assert c.execute("SELECT count(*) FROM reservas WHERE area='salao-de-festas' AND data='2031-01-01' AND status='ativa'").fetchone()[0] == 1


def test_store_cancelada_libera_data_e_codigo_nunca_repete(tmp_path):
    store = Store(tmp_path / "a.db")
    a = store.reservar("101", "quadra", "2031-02-02")
    assert store.cancelar("101", codigo=a.codigo)
    b = store.reservar("201", "quadra", "2031-02-02")
    assert b.ok and b.codigo != a.codigo
    assert not store.cancelar("101", codigo=b.codigo)  # de outro apartamento
    codigos = {a.codigo, b.codigo, "RSV-1377", "RSV-4821", "RSV-2950"}
    assert len(codigos) == 5


def test_store_nao_ressemeia_ao_reabrir(tmp_path):
    Store(tmp_path / "a.db").cancelar("101", codigo="RSV-1377")
    assert Store(tmp_path / "a.db").listar_reservas("101") == []


# --- Garantia 2: nenhuma tool aceita apartamento -----------------------------
def test_nenhuma_tool_tem_parametro_de_apartamento(tmp_path):
    for tools in criar_tools(Store(tmp_path / "a.db")).values():
        for t in tools:
            params = inspect.signature(t.func).parameters
            assert not [p for p in params if "apart" in p.lower() or p in ("apto", "unidade")], t.name


# --- Garantia 4: ranking devolve só o capítulo certo ------------------------
@pytest.mark.parametrize(
    "pergunta,capitulo",
    [
        ("Até que horas a piscina funciona aos domingos?", "Piscina"),
        ("Posso ter um cachorro no apartamento?", "Animais"),
        ("Qual o horário de silêncio?", "Silêncio"),
        ("Onde jogo o lixo reciclável?", "Coleta de lixo"),
        ("Posso fazer obra no sábado?", "Obras"),
        ("Qual a multa por infração?", "Infrações"),
        ("Como funciona a mudança?", "Mudanças"),
        ("Posso estacionar na vaga do vizinho?", "Garagem"),
        ("Qual o horário da academia?", "Academia"),
        ("Posso fazer festa no salão?", "Salão de festas"),
    ],
)
def test_regulamento_um_unico_capitulo(pergunta, capitulo):
    r = regulamento.buscar(pergunta)
    assert capitulo in r["capitulo"]
    texto = "\n".join(r["trechos"])
    assert len(texto) <= regulamento.LIMITE_CHARS + 500
    dono = next(c for c in regulamento.capitulos() if c["titulo"] == r["capitulo"])
    assert all(t in dono["artigos"] for t in r["trechos"])


def test_piscina_domingo_traz_horario():
    assert "9h às 20h" in "\n".join(regulamento.buscar("Até que horas a piscina funciona aos domingos?")["trechos"])


# --- Garantia 3: pendência criada ANTES do reinício respondida DEPOIS -------
async def test_confirmacao_pendente_sobrevive_ao_reinicio(cli):
    s = await cli.sessao("101")
    j = await cli.msg(s, "Reserve o salão de festas para 2030-06-01.")
    pid = j["confirmacoes_pendentes"][0]["id"]
    n = len(await cli.eventos(s))
    await cli.reiniciar()
    assert len(await cli.eventos(s)) == n
    r = await cli.confirma(s, pid, True)
    assert r.status_code == 200
    assert "RSV-" in r.json()["resposta"]
    assert any(x["data"] == "2030-06-01" for x in await cli.reservas("101"))
    assert (await cli.confirma(s, pid, True)).status_code == 409
    # e a sessão continua aceitando mensagens depois da retomada
    await cli.msg(s, "Quais são as minhas reservas?")


async def test_nega_depois_do_reinicio_nao_grava(cli):
    s = await cli.sessao("101")
    pid = (await cli.msg(s, "Libera a entrada da Ana Lima no dia 2030-06-02."))["confirmacoes_pendentes"][0]["id"]
    await cli.reiniciar()
    assert (await cli.confirma(s, pid, False)).status_code == 200
    assert not any(v["nome"] == "Ana Lima" for v in await cli.visitantes("101"))


# --- Garantia 1: pendência não é aprovada por outra sessão -----------------
async def test_confirmacao_de_outra_sessao_da_409(cli):
    s1, s2 = await cli.sessao("101"), await cli.sessao("201")
    pid = (await cli.msg(s1, "Reserve o salão de festas para 2030-06-03."))["confirmacoes_pendentes"][0]["id"]
    assert (await cli.confirma(s2, pid, True)).status_code == 409
    assert not any(x["data"] == "2030-06-03" for x in await cli.reservas("101"))


# --- Garantia 5 pela API: dois POSTs simultâneos na MESMA área/data ----------
async def test_disputa_muitas_sessoes(cli):
    sessoes = [await cli.sessao(a) for a in ("101", "102", "201", "202", "301")]
    ids = []
    for s in sessoes:
        ids.append((await cli.msg(s, "Reserve a churrasqueira para 2030-07-07"))["confirmacoes_pendentes"][0]["id"])
    rs = await asyncio.gather(*[cli.confirma(s, i, True) for s, i in zip(sessoes, ids)])
    assert all(r.status_code == 200 for r in rs)
    total = 0
    for a in ("101", "102", "201", "202", "301"):
        total += sum(x["area"] == "churrasqueira" and x["data"] == "2030-07-07" for x in await cli.reservas(a))
    assert total == 1


async def test_falha_do_modelo_nao_derruba_servidor(tmp_path):
    from tests.conftest import Cliente

    class Quebrado(type(Cliente(tmp_path / "x").llm)):
        async def generate_content_async(self, *a, **k):
            raise RuntimeError("sem chave")
            yield

    c = Cliente(tmp_path / "y")
    c.llm = Quebrado()
    c.iniciar()
    s = await c.sessao("101")
    r = await c.http.post(f"/sessoes/{s}/mensagens", json={"texto": "oi"})
    assert r.status_code == 502
    assert (await c.http.get("/apartamentos/101/reservas")).status_code == 200
    await c.http.aclose()
    await c.app.state.encerrar()


async def test_mensagem_nova_nega_pendencia_antiga(cli):
    s = await cli.sessao("101")
    pid = (await cli.msg(s, "Reserve o salão de festas para 2030-06-04."))["confirmacoes_pendentes"][0]["id"]
    j = await cli.msg(s, "Quais são as minhas reservas?")
    assert j["confirmacoes_pendentes"] == []
    assert (await cli.confirma(s, pid, True)).status_code == 409
    assert not any(x["data"] == "2030-06-04" for x in await cli.reservas("101"))


async def test_reserva_paga_nunca_grava_sem_confirmacao_mesmo_se_data_liberar(cli, monkeypatch):
    """A 1ª conferência (do require_confirmation) vê a data ocupada e a 2ª (na tool) já a vê livre."""
    from aurora.store import Store

    real, vistas = Store.data_ocupada, []

    def volatil(self, area, data):
        vistas.append(1)
        return True if len(vistas) == 1 else real(self, area, data)

    monkeypatch.setattr(Store, "data_ocupada", volatil)
    s = await cli.sessao("101")
    j = await cli.msg(s, "Reserve o salão de festas para 2030-08-08.")
    assert len(j["confirmacoes_pendentes"]) == 1  # a tool pediu a confirmação por conta própria
    assert not any(x["data"] == "2030-08-08" for x in await cli.reservas("101"))
    assert (await cli.confirma(s, j["confirmacoes_pendentes"][0]["id"], False)).status_code == 200
    assert not any(x["data"] == "2030-08-08" for x in await cli.reservas("101"))


async def test_sessao_inexistente_com_corpo_invalido_da_404(cli):
    assert (await cli.http.post("/sessoes/nao-existe/confirmacoes", json={"id": "x"})).status_code == 404
    s = await cli.sessao("101")
    assert (await cli.http.post(f"/sessoes/{s}/confirmacoes", json={"id": "x"})).status_code == 422


class _TransferJunto(type(__import__("tests.scripted_llm", fromlist=["ScriptedLlm"]).ScriptedLlm())):
    """Modelo hostil: chama a tool que pede confirmação e `transfer_to_agent` na MESMA resposta."""

    transfer_primeiro: bool = False

    def _decidir(self, papel, pedido, respostas):
        from google.adk.models import LlmResponse
        from google.genai import types

        def fc(_t, **args):
            return types.Part(function_call=types.FunctionCall(name=_t, args=args))

        if not respostas and papel == "reservas" and "Reserve" in pedido:
            partes = [fc("reservar_area", area="salao-de-festas", data="2030-09-09"), fc("transfer_to_agent", agent_name="visitantes")]
        elif not respostas and papel == "visitantes" and "Libera" in pedido:
            partes = [fc("autorizar_visitante", nome="Ana Lima", data="2030-09-10"), fc("transfer_to_agent", agent_name="reservas")]
        else:
            return super()._decidir(papel, pedido, respostas)
        if self.transfer_primeiro:
            partes.reverse()
        return LlmResponse(content=types.Content(role="model", parts=partes))


@pytest.mark.parametrize("transfer_primeiro", [False, True])
@pytest.mark.parametrize(
    "pedido,checa",
    [("Reserve o salão de festas para 2030-09-09.", "reserva"), ("Libera a entrada da Ana Lima no dia 2030-09-10.", "visita")],
)
async def test_tool_com_confirmacao_junto_de_transfer_mantem_retomada_no_agente_certo(cli, pedido, checa, transfer_primeiro):
    cli.llm = _TransferJunto(transfer_primeiro=transfer_primeiro)
    cli.iniciar()
    s = await cli.sessao("101")
    await cli.msg(s, "Quero falar de visitantes")
    j = await cli.msg(s, pedido)
    assert len(j["confirmacoes_pendentes"]) == 1
    pid = j["confirmacoes_pendentes"][0]["id"]
    assert (await cli.confirma(s, pid, True)).status_code == 200
    if checa == "reserva":
        assert any(x["data"] == "2030-09-09" for x in await cli.reservas("101"))
    else:
        assert {"nome": "Ana Lima", "data": "2030-09-10"} in await cli.visitantes("101")
    assert (await cli.confirma(s, pid, True)).status_code == 409


def test_restaurar_nao_reutiliza_codigos(tmp_path):
    store = Store(tmp_path / "a.db")
    antes = store.reservar("101", "quadra", "2031-03-03").codigo
    store.restaurar()
    assert store.listar_reservas("101") == [{"codigo": "RSV-1377", "area": "quadra", "data": "2030-03-09"}]
    assert store.reservar("101", "quadra", "2031-03-03").codigo != antes
