"""Configuração: caminhos, variáveis de ambiente e modelo padrão."""
import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
DADOS = RAIZ / "dados"

load_dotenv(RAIZ / ".env")  # GOOGLE_API_KEY vem daqui; o arquivo nunca é versionado

# Id do modelo Gemini (confira a lista atual na documentação do AI Studio).
MODELO_PADRAO = "gemini-3.6-flash"


def modelo() -> str:
    return os.environ.get("AURORA_MODEL") or MODELO_PADRAO


def pasta_dados() -> Path:
    return Path(os.environ.get("AURORA_DATA_DIR") or RAIZ / "var")
