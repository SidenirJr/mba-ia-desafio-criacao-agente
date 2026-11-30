"""Armazenamento SQLite dos dados do condomínio (reservas e visitantes).

Cada operação abre a própria conexão curta (thread-safe, sem estado
compartilhado). A exclusividade de "uma reserva ativa por área e data" é
garantida pelo índice único parcial `ux_reserva_ativa`, não por conferência
prévia (Garantia 5).
"""
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import DADOS

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reservas (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE,
    apartamento TEXT NOT NULL,
    area TEXT NOT NULL,
    data TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ativa', 'cancelada'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_reserva_ativa
    ON reservas (area, data) WHERE status = 'ativa';
CREATE TABLE IF NOT EXISTS visitantes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome TEXT NOT NULL,
    data TEXT NOT NULL,
    UNIQUE (apartamento, nome, data)
);
"""


def carregar_areas() -> dict[str, dict]:
    areas = json.loads((DADOS / "areas.json").read_text(encoding="utf-8"))
    return {a["id"]: a for a in areas}


def carregar_apartamentos() -> set[str]:
    aptos = json.loads((DADOS / "apartamentos.json").read_text(encoding="utf-8"))
    return {a["numero"] for a in aptos}


@dataclass
class ResultadoReserva:
    ok: bool
    codigo: str | None = None


class Store:
    def __init__(self, caminho: Path):
        self.caminho = Path(caminho)
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        novo = not self.caminho.exists()
        self._executar(lambda c: c.executescript(_SCHEMA))
        if novo:  # só semeia banco recém-criado: reiniciar não ressemeia
            self.restaurar()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.caminho, timeout=30)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        return c

    def _executar(self, fn):
        c = self._conn()
        try:
            with c:  # transação: commit/rollback
                return fn(c)
        finally:
            c.close()

    def restaurar(self) -> None:
        """Volta reservas e visitantes ao estado de dados/*.json."""
        reservas = json.loads((DADOS / "reservas.json").read_text(encoding="utf-8"))
        visitantes = json.loads((DADOS / "visitantes.json").read_text(encoding="utf-8"))

        def _fn(c):
            c.executescript(_SCHEMA)
            # DELETE (não DROP) preserva sqlite_sequence: códigos de reservas nunca voltam a repetir
            c.execute("DELETE FROM reservas")
            c.execute("DELETE FROM visitantes")
            for r in reservas:
                c.execute(
                    "INSERT INTO reservas (codigo, apartamento, area, data, status)"
                    " VALUES (?, ?, ?, ?, 'ativa')",
                    (r["codigo"], r["apartamento"], r["area"], r["data"]),
                )
            for v in visitantes:
                c.execute(
                    "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
                    (v["apartamento"], v["nome"], v["data"]),
                )

        self._executar(_fn)

    # --- reservas -------------------------------------------------------
    def listar_reservas(self, apartamento: str) -> list[dict]:
        def _fn(c):
            rows = c.execute(
                "SELECT codigo, area, data FROM reservas"
                " WHERE apartamento = ? AND status = 'ativa' ORDER BY data, seq",
                (apartamento,),
            ).fetchall()
            return [{"codigo": r[0], "area": r[1], "data": r[2]} for r in rows]

        return self._executar(_fn)

    def data_ocupada(self, area: str, data: str) -> bool:
        """Só devolve livre/ocupada: nunca de quem é a reserva."""
        return self._executar(
            lambda c: c.execute(
                "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND status = 'ativa'",
                (area, data),
            ).fetchone()
            is not None
        )

    def reservar(self, apartamento: str, area: str, data: str) -> ResultadoReserva:
        def _fn(c):
            # código provisório; o definitivo deriva do seq, que nunca se repete
            cur = c.execute(
                "INSERT INTO reservas (codigo, apartamento, area, data, status)"
                " VALUES (lower(hex(randomblob(8))), ?, ?, ?, 'ativa')",
                (apartamento, area, data),
            )
            codigo = f"RSV-{10000 + cur.lastrowid}"
            c.execute("UPDATE reservas SET codigo = ? WHERE seq = ?", (codigo, cur.lastrowid))
            return codigo

        try:
            return ResultadoReserva(True, self._executar(_fn))
        except sqlite3.IntegrityError:  # índice único parcial: outra reserva ativa venceu
            return ResultadoReserva(False)

    def cancelar(self, apartamento: str, codigo: str = "", area: str = "", data: str = "") -> bool:
        """Cancela (marca 'cancelada') uma reserva ativa DO apartamento. False se não achou."""

        def _fn(c):
            if codigo:
                cur = c.execute(
                    "UPDATE reservas SET status = 'cancelada'"
                    " WHERE apartamento = ? AND codigo = ? AND status = 'ativa'",
                    (apartamento, codigo),
                )
            else:
                cur = c.execute(
                    "UPDATE reservas SET status = 'cancelada'"
                    " WHERE apartamento = ? AND area = ? AND data = ? AND status = 'ativa'",
                    (apartamento, area, data),
                )
            return cur.rowcount > 0

        return self._executar(_fn)

    # --- visitantes -----------------------------------------------------
    def listar_visitantes(self, apartamento: str) -> list[dict]:
        def _fn(c):
            rows = c.execute(
                "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, id",
                (apartamento,),
            ).fetchall()
            return [{"nome": r[0], "data": r[1]} for r in rows]

        return self._executar(_fn)

    def autorizar_visitante(self, apartamento: str, nome: str, data: str) -> None:
        # INSERT OR IGNORE: repetir a mesma autorização não duplica
        self._executar(
            lambda c: c.execute(
                "INSERT OR IGNORE INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
                (apartamento, nome, data),
            )
        )
