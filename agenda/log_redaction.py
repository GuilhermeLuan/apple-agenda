"""Redaction central de segredo em log (02 §4.3, INI-29).

Allowlist no código que loga + redaction como rede de segurança: senha exata,
padrões de token/Basic/Bearer e campos sensíveis. Aplicado no Formatter, então
pega também `exc_info`/traceback formatado.
"""

from __future__ import annotations

import logging
import re
import threading

_LOCK = threading.Lock()
_SEGREDOS: set[str] = set()

_PADROES = (
    (
        re.compile(r"(?i)\b(password|authorization|token|secret|cookie)\b(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"oaa_v1_[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]+"), "Basic [REDACTED]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"), "Bearer [REDACTED]"),
)


def registrar_segredo(valor: str | None) -> None:
    if not valor or len(valor) < 3:
        return
    with _LOCK:
        _SEGREDOS.add(valor)


def limpar_segredos() -> None:
    with _LOCK:
        _SEGREDOS.clear()


def redigir_texto(texto: str) -> str:
    if not texto:
        return texto
    resultado = texto
    with _LOCK:
        segredos = tuple(_SEGREDOS)
    for segredo in sorted(segredos, key=len, reverse=True):
        if segredo in resultado:
            resultado = resultado.replace(segredo, "[REDACTED]")
    for padrao, troca in _PADROES:
        resultado = padrao.sub(troca, resultado)
    return resultado


class RedactionFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        texto = super().format(record)
        return redigir_texto(texto)


def instalar_redaction(handler: logging.Handler) -> None:
    if not isinstance(getattr(handler, "formatter", None), RedactionFormatter):
        handler.setFormatter(RedactionFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
