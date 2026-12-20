"""Aliases fixos de calendário/lista, ids estáveis e checagem de escopo.

Os aliases são fechados (`docs/02-seguranca.md` §3.2). O alias é derivado do
nome exibido do calendário (ou do último segmento do href, como fallback),
sem tabela nova no banco.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import unicodedata
from collections.abc import Mapping
from typing import Iterable

from agenda.config import (
    ALIASES,
    ALIASES_EVENTOS,
    ALIASES_PADRAO,
    ALIAS_LEMBRETES,
)
from agenda.errors import ESCOPO_INSUFICIENTE, Forbidden
from agenda.router import RequestContext
from agenda.tokens import TokenInfo

ACOES = ("read", "create", "update", "delete")

_ALIAS_RES = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ESCOPO_PARTS = re.compile(r"^[a-z_]+:[a-z0-9_*-]+:[a-z]+$")


def calendar_id_de_href(href: str) -> str:
    """`cal_` + 12 hex do SHA-256 do href canônico (03 §5.7)."""
    return "cal_" + hashlib.sha256(href.encode("utf-8")).hexdigest()[:12]


def normalizar_nome(valor: object) -> str:
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    sem_acento = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(sem_acento.casefold().split())


def alias_do_calendario(
    linha: sqlite3.Row | dict,
    aliases: Mapping[str, str] | None = None,
) -> str | None:
    """Alias canônico do calendário/lista, ou None quando não é um dos conhecidos.

    `aliases` mapeia alias -> nome exibido configurado (Settings.aliases); sem
    ele vale o mapa padrão (`Pessoal`, `Trabalho`, ..., `Lembretes`). A
    comparação normaliza acento, caixa e espaços, como na v1.
    """
    mapa = aliases if aliases is not None else ALIASES_PADRAO
    tipo = linha["tipo"] if "tipo" in linha.keys() else None
    nome = normalizar_nome(linha["nome"] if "nome" in linha.keys() else "")
    href = str(linha["href"] if "href" in linha.keys() else "")

    candidatos = [nome]
    segmento = href.strip("/").rsplit("/", 1)[-1] if href.strip("/") else ""
    if segmento:
        candidatos.append(normalizar_nome(segmento.removesuffix(".ics")))

    if tipo == "reminders":
        alvo = normalizar_nome(
            mapa.get(ALIAS_LEMBRETES, ALIASES_PADRAO[ALIAS_LEMBRETES])
        )
        alvos = {alvo}
        # Compatibilidade com o fallback da v1 quando o alvo não foi trocado.
        if alvo == normalizar_nome(ALIASES_PADRAO[ALIAS_LEMBRETES]):
            alvos.update({ALIAS_LEMBRETES, "reminders", "reminders list"})
        for candidato in candidatos:
            if candidato in alvos:
                return ALIAS_LEMBRETES
        return None

    for candidato in candidatos:
        for alias in ALIASES_EVENTOS:
            alvo = normalizar_nome(
                mapa.get(alias, ALIASES_PADRAO[alias])
            )
            if candidato == alvo:
                return alias
    return None


def recurso_do_alias(alias: str) -> str | None:
    if alias == ALIAS_LEMBRETES:
        return "reminders"
    if alias in ALIASES_EVENTOS:
        return "events"
    return None


def escopo_valido(escopo: str) -> bool:
    if escopo == "audit:read":
        return True
    if "*" in escopo:
        # Aceita padrões de rota (`events:*:read`), desde que bem formados.
        partes = escopo.split(":")
        if len(partes) != 3:
            return False
        recurso, alias, acao = partes
        if recurso not in {"events", "reminders"}:
            return False
        if acao not in ACOES:
            return False
        return alias == "*" or bool(_ALIAS_RES.match(alias))
    partes = escopo.split(":")
    if len(partes) != 3:
        return False
    recurso, alias, acao = partes
    if recurso == "reminders" and alias != ALIAS_LEMBRETES:
        return False
    if recurso == "events" and alias == ALIAS_LEMBRETES:
        return False
    if recurso not in {"events", "reminders"} or acao not in ACOES:
        return False
    return alias in ALIASES


def escopo_permitido(escopo: str, padrao: str) -> bool:
    """Casa um escopo concreto do token com um padrão de rota."""
    if padrao == escopo:
        return True
    if padrao == "*":
        return True
    if padrao.count(":") != escopo.count(":"):
        return False
    p = padrao.split(":")
    e = escopo.split(":")
    if padrao == "audit:read" or escopo == "audit:read":
        return padrao == escopo
    if len(p) != 3 or len(e) != 3:
        return False
    return (
        (p[0] == "*" or p[0] == e[0])
        and (p[1] == "*" or p[1] == e[1])
        and (p[2] == "*" or p[2] == e[2])
    )


def token_tem_escopo(token: TokenInfo | None, escopo: str) -> bool:
    if token is None:
        return False
    return any(escopo_permitido(e, escopo) for e in token.escopos)


def token_tem_algum(token: TokenInfo | None, recurso: str, acao: str) -> bool:
    if token is None:
        return False
    return any(
        escopo_permitido(e, f"{recurso}:*:{acao}") for e in token.escopos
    )


def aliases_permitidos(token: TokenInfo | None, recurso: str, acao: str) -> tuple[str, ...]:
    if token is None:
        return ()
    permitidos = []
    for alias in ALIASES:
        if recurso_do_alias(alias) != recurso:
            continue
        if token_tem_escopo(token, f"{recurso}:{alias}:{acao}"):
            permitidos.append(alias)
    return tuple(permitidos)


def exigir_escopo(ctx: RequestContext, recurso: str, alias: str, acao: str) -> None:
    """Ponto central de decisão de escopo para um alias concreto."""
    alvo = f"{recurso}:{alias}:{acao}"
    if not token_tem_escopo(ctx.token, alvo):
        raise Forbidden(ESCOPO_INSUFICIENTE)


def rota_autorizada(token: TokenInfo | None, scopes: Iterable[str]) -> bool:
    padroes = tuple(scopes)
    if not padroes:
        return True
    if token is None:
        return False
    return any(
        any(escopo_permitido(escopo_token, padrao) for padrao in padroes)
        for escopo_token in token.escopos
    )
