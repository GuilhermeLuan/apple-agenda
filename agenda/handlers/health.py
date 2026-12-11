"""GET /v1/health — saúde do serviço sem chamar a Apple.

Formato do `docs/04-contrato-api.md` §4.1: `checks` aninhado. Nesta issue o
banco é conferido de fato (é barato); credencial e CalDAV ficam em `unknown`
até a F10 (INI-28) ligar a verificação ativa de 5 minutos.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from agenda import __version__
from agenda.router import RequestContext

NAO_VERIFICADO = "unknown"
MOTIVO_F10 = "Verificação ativa chega na F10"


def _agora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _checar_banco(ctx: RequestContext) -> dict[str, Any]:
    """Abre o banco e faz uma leitura trivial. Nada de chamada externa."""
    try:
        con = sqlite3.connect(str(ctx.settings.db_path), timeout=1)
    except sqlite3.Error as exc:
        return {"status": "error", "message": f"Banco indisponível: {type(exc).__name__}"}
    try:
        con.execute("SELECT 1").fetchone()
    except sqlite3.Error as exc:
        return {"status": "error", "message": f"Banco não responde: {type(exc).__name__}"}
    finally:
        con.close()
    return {"status": "ok"}


def health(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    banco = _checar_banco(ctx)
    geral = "ok" if banco["status"] == "ok" else "degraded"
    return 200, {
        "status": geral,
        "version": __version__,
        "server_time": _agora(),
        "checks": {
            "database": banco,
            "apple_credential": {"status": NAO_VERIFICADO, "message": MOTIVO_F10},
            "caldav": {"status": NAO_VERIFICADO, "message": MOTIVO_F10},
        },
    }
