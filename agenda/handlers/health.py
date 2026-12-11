"""GET /v1/health — saúde do serviço sem chamar a Apple."""

from __future__ import annotations

from typing import Any

from agenda import __version__
from agenda.router import RequestContext

CREDENCIAL_DESCONHECIDA = "desconhecida"


def health(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    """Valores estáticos nesta fase; a verificação real chega na issue de sync."""
    return 200, {
        "status": "ok",
        "version": __version__,
        "db": "ok",
        "ultimo_sync": None,
        "credencial": CREDENCIAL_DESCONHECIDA,
    }
