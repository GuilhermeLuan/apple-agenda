"""Limite de taxa em memória por token (token bucket, 02 §7.2).

Zera no reinício do processo, como o documento aceita. O relógio é injetável
para testes determinísticos.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    atualizado: float


class RateLimiter:
    def __init__(self, relogio=time.monotonic) -> None:
        self._relogio = relogio
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], _Bucket] = {}

    def consumir(
        self,
        chave: str,
        categoria: str,
        *,
        por_minuto: int,
        burst: int,
        custo: float = 1.0,
    ) -> tuple[bool, int, int]:
        """Consome um token. Devolve (permitido, retry_after_s, restantes)."""
        agora = float(self._relogio())
        taxa = por_minuto / 60.0
        capacidade = float(max(1, burst))
        with self._lock:
            bucket = self._buckets.get((chave, categoria))
            if bucket is None:
                bucket = _Bucket(capacidade, agora)
                self._buckets[(chave, categoria)] = bucket
            decorrido = max(0.0, agora - bucket.atualizado)
            bucket.tokens = min(capacidade, bucket.tokens + decorrido * taxa)
            bucket.atualizado = agora
            if bucket.tokens >= custo:
                bucket.tokens -= custo
                return True, 0, int(bucket.tokens)
            faltando = (custo - bucket.tokens) / taxa if taxa > 0 else 60.0
            retry = max(1, int(faltando + 0.999))
            return False, retry, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


# (limite por minuto, burst) de cada categoria
LIMITES: dict[str, tuple[int, int]] = {
    "read": (120, 20),
    "write": (30, 5),
    "delete": (10, 2),
    "heavy": (6, 1),
    "audit": (10, 2),
    "health": (30, 5),
    "auth": (20, 5),
}
