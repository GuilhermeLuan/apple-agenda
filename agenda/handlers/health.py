"""GET /v1/health — saúde do serviço sem chamar a Apple.

Formato do `docs/04-contrato-api.md` §4.1: `checks` aninhado. O banco é
conferido de fato, em modo somente leitura e exigindo esquema migrado; banco
ausente, vazio ou ilegível vira 503 `BANCO_INDISPONIVEL`. Credencial e CalDAV
ficam em `unknown` até a F10 (INI-28) ligar a verificação ativa de 5 minutos.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agenda import __version__
from agenda.errors import BANCO_INDISPONIVEL, AppError
from agenda.router import RequestContext
from agenda.storage.db import current_version

NAO_VERIFICADO = "unknown"
MOTIVO_F10 = "Verificação ativa chega na F10"


class BancoIndisponivel(AppError):
    """503 BANCO_INDISPONIVEL (AppError puro seria 500)."""

    status = 503
    code = BANCO_INDISPONIVEL


def _agora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _checar_banco(settings) -> None:
    """Abre o banco em mode=ro e exige schema_version >= 1.

    `sqlite3.connect` cria o arquivo e `SELECT 1` passa em banco vazio; por isso
    a leitura é somente leitura e a versão do esquema é obrigatória.
    """
    caminho = Path(settings.db_path)
    memoria = str(caminho) == ":memory:"
    if not memoria and not caminho.is_file():
        raise BancoIndisponivel(details={"motivo": "arquivo ausente"})

    if memoria:
        try:
            con = sqlite3.connect(caminho, timeout=1)
        except sqlite3.Error as exc:
            raise BancoIndisponivel(details={"motivo": "abertura recusada"}) from exc
    else:
        try:
            con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True, timeout=1)
        except sqlite3.Error as exc:
            raise BancoIndisponivel(details={"motivo": "abertura recusada"}) from exc

    try:
        if current_version(con) < 1:
            raise BancoIndisponivel(details={"motivo": "esquema ausente"})
        con.execute("SELECT 1").fetchone()
    except sqlite3.Error as exc:
        raise BancoIndisponivel(details={"motivo": "consulta recusada"}) from exc
    finally:
        con.close()


def health(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    _checar_banco(ctx.settings)
    return 200, {
        "status": "ok",
        "version": __version__,
        "server_time": _agora(),
        "checks": {
            "database": {"status": "ok"},
            "apple_credential": {"status": NAO_VERIFICADO, "message": MOTIVO_F10},
            "caldav": {"status": NAO_VERIFICADO, "message": MOTIVO_F10},
        },
    }
