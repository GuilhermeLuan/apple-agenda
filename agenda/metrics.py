"""Contador de erros por código, em memória, para observabilidade (INI-35)."""

from __future__ import annotations

import threading
from collections import Counter

_LOCK = threading.Lock()
_ERROS: Counter[str] = Counter()


def incrementar(codigo: str) -> None:
    with _LOCK:
        _ERROS[codigo] += 1


def snapshot() -> dict[str, int]:
    with _LOCK:
        return dict(sorted(_ERROS.items()))


def reset() -> None:
    with _LOCK:
        _ERROS.clear()
