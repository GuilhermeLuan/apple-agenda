"""GET /v1/audit (04 §4.9, F11): consulta somente leitura da auditoria."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from agenda.errors import (
    JANELA_EXCEDIDA,
    REQUISICAO_INVALIDA,
    AppError,
)
from agenda.router import RequestContext
from agenda.storage.db import connect
from agenda.storage.repo import AuditRepo
from agenda.validacao import query_permitida, validar_iso_datetime

SCOPES = ("audit:read",)
ACOES = (
    "event.create",
    "event.update",
    "event.delete",
    "reminder.create",
    "reminder.complete",
)
_FMT = "%Y-%m-%dT%H:%M:%SZ"


def registrar(router) -> None:
    router.add("GET", "/v1/audit", consultar, scopes=SCOPES)


def _iso(valor: datetime) -> str:
    return valor.astimezone(timezone.utc).strftime(_FMT)


def _fingerprint(de: str, ate: str, agente: str | None, acao: str | None) -> str:
    base = json.dumps([de, ate, agente, acao], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def _codificar_cursor(audit_id: int, impressao: str) -> str:
    texto = f"v1|{audit_id}|{impressao}".encode("utf-8")
    return base64.urlsafe_b64encode(texto).decode("ascii").rstrip("=")


def _decodificar_cursor(cursor: str, impressao: str) -> int:
    try:
        completar = "=" * (-len(cursor) % 4)
        texto = base64.urlsafe_b64decode(cursor + completar).decode("utf-8")
        versao, audit_id, fp = texto.split("|", 2)
        if versao != "v1" or fp != impressao or not audit_id.isdigit():
            raise ValueError("cursor inválido")
        identificador = int(audit_id)
        if identificador <= 0:
            raise ValueError("cursor inválido")
        return identificador
    except Exception:
        raise AppError(REQUISICAO_INVALIDA) from None


def _resumo(texto: Any) -> dict[str, Any] | None:
    if texto is None:
        return None
    if isinstance(texto, str):
        if not texto.strip():
            return None
        try:
            dados = json.loads(texto)
        except (TypeError, ValueError):
            return None
    else:
        dados = texto
    if not isinstance(dados, dict):
        return None
    return {
        "title": dados.get("title"),
        "start": dados.get("start"),
        "end": dados.get("end"),
    }


def consultar(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    q = query_permitida(ctx, ("from", "to", "agent", "action", "limit", "cursor"))
    agora = datetime.now(timezone.utc).replace(microsecond=0)
    ate = (
        validar_iso_datetime(q.get("to"), "to")
        if q.get("to") is not None
        else agora
    )
    de = (
        validar_iso_datetime(q.get("from"), "from")
        if q.get("from") is not None
        else ate - timedelta(hours=24)
    )
    if de >= ate:
        raise AppError(REQUISICAO_INVALIDA)
    if ate - de > timedelta(days=90):
        dias = math.ceil((ate - de).total_seconds() / 86400)
        raise AppError(
            JANELA_EXCEDIDA,
            details={"from": _iso(de), "to": _iso(ate), "dias": dias},
        )
    de_txt, ate_txt = _iso(de), _iso(ate)

    agente = q.get("agent")
    if agente is not None and (not isinstance(agente, str) or not agente):
        raise AppError(REQUISICAO_INVALIDA)
    acao = q.get("action")
    if acao is not None and acao not in ACOES:
        raise AppError(REQUISICAO_INVALIDA)

    limite = 50
    if q.get("limit") is not None:
        bruto = str(q["limit"])
        if not bruto.isdigit() or not 1 <= int(bruto) <= 100:
            raise AppError(REQUISICAO_INVALIDA)
        limite = int(bruto)

    impressao = _fingerprint(de_txt, ate_txt, agente, acao)
    cursor_id = None
    if q.get("cursor") is not None:
        if not isinstance(q["cursor"], str) or not q["cursor"]:
            raise AppError(REQUISICAO_INVALIDA)
        cursor_id = _decodificar_cursor(q["cursor"], impressao)

    conn = connect(ctx.settings.db_path)
    try:
        linhas = AuditRepo.consultar(
            conn,
            de=de_txt,
            ate=ate_txt,
            agente=agente,
            acao=acao,
            limite=limite + 1,
            cursor=cursor_id,
        )
    finally:
        conn.close()

    tem_mais = len(linhas) > limite
    pagina = linhas[:limite]
    itens = [
        {
            "id": linha["audit_id"],
            "at": linha["ts"],
            "agent": linha["agente"],
            "action": linha["acao"],
            "target": {
                "type": linha["recurso_tipo"],
                "id": linha["recurso_id"],
                "alias": linha["alias"],
                "uid": linha["uid"],
                "calendar_id": linha["calendar_id"],
            },
            "result": linha["resultado"],
            "request_id": linha["request_id"],
            "summary_before": _resumo(linha["antes"]),
            "summary_after": _resumo(linha["depois"]),
        }
        for linha in pagina
    ]
    next_cursor = (
        _codificar_cursor(int(pagina[-1]["audit_id"]), impressao)
        if tem_mais and pagina
        else None
    )
    return 200, {
        "items": itens,
        "has_more": bool(tem_mais),
        "next_cursor": next_cursor,
    }
