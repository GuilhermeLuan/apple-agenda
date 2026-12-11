"""Envelope único de resposta e geração de request_id."""

from __future__ import annotations

import uuid
from typing import Any


def new_request_id() -> str:
    """Identificador curto e opaco para uma requisição."""
    return "req_" + uuid.uuid4().hex[:8].upper()


def ok(data: Any, request_id: str, meta: dict | None = None) -> dict:
    """Envelope de sucesso."""
    envelope: dict[str, Any] = {"ok": True, "data": data}
    if meta is not None:
        envelope["meta"] = meta
    envelope["request_id"] = request_id
    return envelope


def fail(
    code: str,
    message: str,
    request_id: str,
    details: dict | None = None,
) -> dict:
    """Envelope de erro."""
    erro: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        erro["details"] = details
    return {"ok": False, "error": erro, "request_id": request_id}
