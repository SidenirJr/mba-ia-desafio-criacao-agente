import httpx
import pytest

from aurora.api import create_app
from tests.scripted_llm import ScriptedLlm


class Cliente:
    """App ASGI + cliente HTTP sobre uma pasta de dados; `reiniciar()` recria tudo."""

    def __init__(self, pasta):
        self.pasta = pasta
        self.llm = ScriptedLlm()
        self.http = None
        self.iniciar()

    def iniciar(self):
        self.app = create_app(model=self.llm, data_dir=self.pasta)
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://aurora", timeout=60
        )

    async def reiniciar(self):
        await self.http.aclose()
        await self.app.state.encerrar()  # equivale a Ctrl+C na API
        self.iniciar()  # novo App/Runner/serviços sobre os MESMOS arquivos

    async def sessao(self, apto="101") -> str:
        r = await self.http.post("/sessoes", json={"apartamento": apto})
        assert r.status_code == 201
        return r.json()["session_id"]

    async def msg(self, sid, texto):
        r = await self.http.post(f"/sessoes/{sid}/mensagens", json={"texto": texto})
        assert r.status_code == 200, r.text
        return r.json()

    async def confirma(self, sid, id_, ok):
        return await self.http.post(f"/sessoes/{sid}/confirmacoes", json={"id": id_, "confirmado": ok})

    async def reservas(self, apto):
        return (await self.http.get(f"/apartamentos/{apto}/reservas")).json()

    async def visitantes(self, apto):
        return (await self.http.get(f"/apartamentos/{apto}/visitantes")).json()

    async def eventos(self, sid):
        return (await self.http.get(f"/sessoes/{sid}/eventos")).json()


@pytest.fixture
async def cli(tmp_path):
    c = Cliente(tmp_path)
    yield c
    await c.http.aclose()
    await c.app.state.encerrar()
