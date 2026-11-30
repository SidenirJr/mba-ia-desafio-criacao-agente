"""Restaura reservas e visitantes de dados/*.json e APAGA as sessões.

Pare a API antes de rodar: `uv run python -m aurora.restaurar`.
"""
from . import config
from .store import Store


def main() -> None:
    pasta = config.pasta_dados()
    Store(pasta / "aurora.db").restaurar()
    for arq in pasta.glob("sessoes.db*"):  # sessoes.db, -wal, -shm
        arq.unlink()
    print(f"Dados restaurados e sessões apagadas em {pasta}")


if __name__ == "__main__":
    main()
