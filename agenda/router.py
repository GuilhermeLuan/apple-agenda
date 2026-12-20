"""Router por método + caminho, com parâmetro de caminho `{id}`."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import unquote

from agenda.config import Settings
from agenda.tokens import TokenInfo

# Rotas que podem nascer sem escopo explícito (06-interfaces.md §4).
ROTAS_SEM_ESCOPO = frozenset({"/v1/health"})

_PARAM = re.compile(r"^[a-z_][a-z0-9_]{0,31}$")


@dataclass
class RequestContext:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    request_id: str
    token: TokenInfo | None
    settings: Settings
    response_headers: dict[str, str] = field(default_factory=dict)
    response_meta: dict[str, Any] | None = None
    limiter: Any = None


Handler = Callable[[RequestContext, dict[str, str]], tuple[int, Any]]


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    handler: Handler
    scopes: tuple[str, ...]
    regex: re.Pattern[str] | None = None


def _compilar(pattern: str) -> re.Pattern[str]:
    if not pattern.startswith("/"):
        raise ValueError(f"padrão de rota deve começar com '/': {pattern!r}")
    partes: list[str] = []
    vistos: set[str] = set()
    for segmento in pattern.strip("/").split("/"):
        if segmento.startswith("{") and segmento.endswith("}"):
            nome = segmento[1:-1]
            if not _PARAM.match(nome):
                raise ValueError(f"nome de parâmetro inválido em {pattern!r}: {nome!r}")
            if nome in vistos:
                raise ValueError(f"parâmetro duplicado em {pattern!r}: {nome!r}")
            vistos.add(nome)
            partes.append(f"(?P<{nome}>[^/]+)")
        elif "{" in segmento or "}" in segmento:
            raise ValueError(f"segmento de parâmetro malformado em {pattern!r}: {segmento!r}")
        else:
            partes.append(re.escape(segmento))
    corpo = "/".join(partes)
    return re.compile(f"^/{corpo}$")


class Router:
    def __init__(self) -> None:
        self._rotas: list[Route] = []

    def add(
        self,
        method: str,
        pattern: str,
        handler: Handler,
        scopes: tuple[str, ...] = (),
    ) -> None:
        metodo = method.upper().strip()
        if not metodo:
            raise ValueError("método de rota vazio")
        if not callable(handler):
            raise ValueError(f"handler de {metodo} {pattern} não é chamável")
        escopos = tuple(scopes)
        if not escopos and pattern not in ROTAS_SEM_ESCOPO:
            raise ValueError(
                f"rota {metodo} {pattern} sem escopo explícito; declare scopes ou "
                "inclua a rota em ROTAS_SEM_ESCOPO"
            )
        regex = _compilar(pattern)
        for rota in self._rotas:
            if rota.method == metodo and rota.pattern == pattern:
                raise ValueError(f"rota duplicada: {metodo} {pattern}")
        self._rotas.append(Route(metodo, pattern, handler, escopos, regex))

    def match(self, method: str, path: str) -> tuple[Route, dict[str, str]] | None:
        metodo = method.upper()
        for rota in self._rotas:
            if rota.method != metodo:
                continue
            achado = (rota.regex or _compilar(rota.pattern)).match(path)
            if achado:
                params = {nome: unquote(valor) for nome, valor in achado.groupdict().items()}
                return rota, params
        return None

    def has_path(self, path: str) -> bool:
        """True quando o caminho existe com outro método (vira 405, não 404)."""
        for rota in self._rotas:
            if (rota.regex or _compilar(rota.pattern)).match(path):
                return True
        return False

    def metodos(self, path: str) -> tuple[str, ...]:
        """Métodos registrados para o caminho (para o header Allow do 405)."""
        return tuple(
            rota.method
            for rota in self._rotas
            if (rota.regex or _compilar(rota.pattern)).match(path)
        )

    def routes(self) -> tuple[Route, ...]:
        return tuple(self._rotas)
