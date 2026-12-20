"""GET /v1/calendars (04 §4.2, F1): calendários permitidos pelo token."""

from __future__ import annotations

from typing import Any

from agenda.aliases import (
    ALIASES,
    alias_do_calendario,
    recurso_do_alias,
    token_tem_algum,
    token_tem_escopo,
)
from agenda.errors import ESCOPO_INSUFICIENTE, Forbidden
from agenda.router import RequestContext
from agenda.services import sincronizar_calendarios
from agenda.storage.db import connect

SCOPES = (
    "events:pessoal:read",
    "events:trabalho:read",
    "events:faculdade:read",
    "events:estudos:read",
    "reminders:lembretes:read",
)


def registrar(router) -> None:
    router.add("GET", "/v1/calendars", listar, scopes=SCOPES)


def listar(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    if not (
        token_tem_algum(ctx.token, "events", "read")
        or token_tem_algum(ctx.token, "reminders", "read")
    ):
        raise Forbidden(ESCOPO_INSUFICIENTE)

    conn = connect(ctx.settings.db_path)
    try:
        linhas = sincronizar_calendarios(conn, ctx.settings)
    finally:
        conn.close()

    por_alias: dict[str, Any] = {}
    for linha in linhas:
        alias = alias_do_calendario(linha, ctx.settings.aliases)
        if alias is None:
            continue
        recurso = recurso_do_alias(alias)
        if recurso is None:
            continue
        if not token_tem_escopo(ctx.token, f"{recurso}:{alias}:read"):
            continue
        if alias not in por_alias:
            por_alias[alias] = {
                "id": linha["calendar_id"],
                "name": linha["nome"],
                "type": linha["tipo"],
                "color": linha["cor"],
                "read_only": bool(linha["somente_leitura"]),
            }

    itens = [por_alias[alias] for alias in ALIASES if alias in por_alias]
    return 200, {"items": itens}
