"""Validação estrita de entrada (02 §5.1, 04 §1).

JSON: UTF-8 válido, profundidade máxima 5, sem chave duplicada, sem coerção de
tipo e sem ecoar valor cru nos detalhes de erro.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agenda.errors import (
    FUSO_INVALIDO,
    PARAMETROS_OBRIGATORIOS,
    REQUISICAO_INVALIDA,
    VALIDACAO_FALHOU,
    AppError,
    ValidationError,
)
from agenda.router import RequestContext
from agenda.timezones import UTC

_RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATA_HORA = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:?\d{2})?$"
)
_TZ_RE = re.compile(r"^[A-Za-z0-9_+\-/]+$")


class _Duplicado(Exception):
    pass


def _sem_duplicata(pares: list[tuple[str, Any]]) -> dict[str, Any]:
    saida: dict[str, Any] = {}
    for chave, valor in pares:
        if chave in saida:
            raise _Duplicado(chave)
        saida[chave] = valor
    return saida


def _rejeitar_constante(_valor: str) -> Any:
    raise ValueError("constante não permitida")


def _profundidade(valor: Any, nivel: int = 0) -> int:
    if nivel > 5:
        raise ValueError("profundidade")
    if isinstance(valor, dict):
        for item in valor.values():
            _profundidade(item, nivel + 1)
    elif isinstance(valor, list):
        for item in valor:
            _profundidade(item, nivel + 1)
    return nivel


def ler_json_corpo(ctx: RequestContext, *, obrigatorio: bool = True) -> Any:
    """Lê o corpo JSON estrito. Corpo vazio é `None` se não obrigatório."""
    bruto = ctx.body
    if not bruto:
        if obrigatorio:
            raise AppError(REQUISICAO_INVALIDA)
        return None
    try:
        texto = bruto.decode("utf-8")
        dados = json.loads(
            texto,
            object_pairs_hook=_sem_duplicata,
            parse_constant=_rejeitar_constante,
        )
        _profundidade(dados)
        _exigir_unicode_valido(dados)
    except (_Duplicado, ValueError, UnicodeEncodeError, UnicodeDecodeError, RecursionError):
        raise AppError(REQUISICAO_INVALIDA) from None
    return dados


def _exigir_unicode_valido(valor: Any) -> None:
    if isinstance(valor, str):
        valor.encode("utf-8")
    elif isinstance(valor, dict):
        for chave, item in valor.items():
            if isinstance(chave, str):
                chave.encode("utf-8")
            _exigir_unicode_valido(item)
    elif isinstance(valor, list):
        for item in valor:
            _exigir_unicode_valido(item)


def exigir_objeto(dados: Any) -> dict[str, Any]:
    if not isinstance(dados, dict):
        raise ValidationError(
            VALIDACAO_FALHOU,
            details={"campos": [{"campo": "corpo", "motivo": "deve ser um objeto"}]},
        )
    return dados


def validar_chaves(
    dados: dict[str, Any],
    *,
    permitidas: Iterable[str],
    obrigatorias: Iterable[str] = (),
) -> None:
    permitidas_set = set(permitidas)
    obrigatorias_lista = list(obrigatorias)
    faltando = [campo for campo in obrigatorias_lista if campo not in dados]
    if faltando:
        raise AppError(PARAMETROS_OBRIGATORIOS, details={"campos": faltando})
    invalidos = [
        {"campo": chave, "motivo": "desconhecido"}
        for chave in dados
        if chave not in permitidas_set
    ]
    if invalidos:
        raise ValidationError(VALIDACAO_FALHOU, details={"campos": invalidos})


def invalido(campo: str, motivo: str) -> AppError:
    return ValidationError(
        VALIDACAO_FALHOU,
        details={"campos": [{"campo": campo, "motivo": motivo}]},
    )


def varios_invalidos(itens: list[tuple[str, str]]) -> AppError:
    return ValidationError(
        VALIDACAO_FALHOU,
        details={"campos": [{"campo": c, "motivo": m} for c, m in itens]},
    )


def _nfc(texto: str) -> str:
    return unicodedata.normalize("NFC", texto)


def validar_titulo(valor: Any, campo: str = "title") -> str:
    if not isinstance(valor, str):
        raise invalido(campo, "deve ser texto")
    texto = _nfc(valor).strip()
    if not texto:
        raise invalido(campo, "não pode ser vazio")
    if len(texto) > 255:
        raise invalido(campo, "tamanho máximo 255")
    if any(ord(c) < 32 or ord(c) == 127 for c in texto):
        raise invalido(campo, "contém caractere de controle")
    return texto


def validar_local(valor: Any, campo: str = "location") -> str:
    if valor is None:
        return ""
    if not isinstance(valor, str):
        raise invalido(campo, "deve ser texto")
    texto = _nfc(valor)
    if len(texto) > 255:
        raise invalido(campo, "tamanho máximo 255")
    if any(ord(c) < 32 or ord(c) == 127 for c in texto):
        raise invalido(campo, "contém caractere de controle")
    return texto


def validar_notas(valor: Any, campo: str = "notes") -> str:
    if valor is None:
        return ""
    if not isinstance(valor, str):
        raise invalido(campo, "deve ser texto")
    texto = _nfc(valor).replace("\r\n", "\n").replace("\r", "\n")
    texto = texto.replace("\u2028", "\n").replace("\u2029", "\n")
    if len(texto) > 8000:
        raise invalido(campo, "tamanho máximo 8000")
    for c in texto:
        o = ord(c)
        if o == 0 or o == 127 or (o < 32 and c not in "\t\n"):
            raise invalido(campo, "contém caractere de controle")
    return texto


def validar_bool(valor: Any, campo: str) -> bool:
    if not isinstance(valor, bool):
        raise invalido(campo, "deve ser booleano")
    return valor


def validar_prioridade(valor: Any, campo: str = "priority") -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise invalido(campo, "deve ser inteiro de 0 a 9")
    if not 0 <= valor <= 9:
        raise invalido(campo, "deve ser inteiro de 0 a 9")
    return valor


def validar_tz(nome: Any, padrao: str) -> tuple[str, ZoneInfo]:
    escolhido = padrao if nome is None else nome
    if not isinstance(escolhido, str) or not _TZ_RE.match(escolhido) or len(escolhido) > 100:
        raise AppError(FUSO_INVALIDO)
    try:
        return escolhido, ZoneInfo(escolhido)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise AppError(FUSO_INVALIDO) from None


def parse_data(texto: str, campo: str) -> date:
    if not isinstance(texto, str) or not _RE_DATA.match(texto):
        raise AppError(REQUISICAO_INVALIDA)
    try:
        valor = date.fromisoformat(texto)
    except ValueError:
        raise AppError(REQUISICAO_INVALIDA) from None
    if not 1970 <= valor.year <= 2100:
        raise AppError(REQUISICAO_INVALIDA)
    return valor


def parse_data_hora(
    texto: Any,
    campo: str,
    *,
    aceitar_data: bool = False,
) -> tuple[datetime | date, bool]:
    """Devolve (valor, dia_inteiro). Datetime sempre aware convertido para UTC."""
    if not isinstance(texto, str):
        raise invalido(campo, "deve ser texto ISO 8601")
    if _RE_DATA.match(texto):
        if not aceitar_data:
            raise invalid_due_ou_data(campo)
        try:
            valor_data = date.fromisoformat(texto)
        except ValueError:
            raise invalido(campo, "data inválida") from None
        if not 1970 <= valor_data.year <= 2100:
            raise invalido(campo, "ano fora da faixa")
        return valor_data, True

    if not _DATA_HORA.match(texto):
        raise invalido(campo, "data/hora inválida")
    normalizado = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        valor = datetime.fromisoformat(normalizado)
    except ValueError:
        raise invalido(campo, "data/hora inválida") from None
    if valor.tzinfo is None:
        raise AppError(FUSO_INVALIDO)
    if not 1970 <= valor.year <= 2100:
        raise invalido(campo, "ano fora da faixa")
    if aceitar_data:
        return valor.astimezone(UTC), False
    return valor.astimezone(UTC), False


def invalid_due_ou_data(campo: str) -> AppError:
    if campo == "due":
        return AppError(FUSO_INVALIDO)
    return invalido(campo, "data/hora com fuso obrigatório")


def validar_iso_datetime(texto: Any, campo: str) -> datetime:
    if not isinstance(texto, str):
        raise AppError(REQUISICAO_INVALIDA)
    if not _DATA_HORA.match(texto):
        raise AppError(REQUISICAO_INVALIDA)
    normalizado = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        valor = datetime.fromisoformat(normalizado)
    except ValueError:
        raise AppError(REQUISICAO_INVALIDA) from None
    if valor.tzinfo is None:
        raise AppError(REQUISICAO_INVALIDA)
    return valor.astimezone(UTC)


def query_permitida(ctx: RequestContext, permitidas: Iterable[str]) -> dict[str, str | None]:
    aceitas = set(permitidas)
    saida: dict[str, str | None] = {}
    for chave, valores in ctx.query.items():
        if chave not in aceitas:
            raise AppError(REQUISICAO_INVALIDA)
        if len(valores) > 1:
            raise AppError(REQUISICAO_INVALIDA)
        saida[chave] = valores[0] if valores else None
    return saida


def query_obrigatoria(valores: dict[str, str | None], campos: Iterable[str]) -> None:
    faltando = [c for c in campos if not valores.get(c)]
    if faltando:
        raise AppError(PARAMETROS_OBRIGATORIOS, details={"campos": faltando})


def formatar_ts_utc(valor: datetime) -> str:
    return valor.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validar_idempotency_key(valor: str | None) -> str:
    from agenda.errors import IDEMPOTENCY_KEY_AUSENTE

    if valor is None or valor == "":
        raise AppError(IDEMPOTENCY_KEY_AUSENTE)
    if not isinstance(valor, str) or not 8 <= len(valor) <= 128:
        raise invalido("Idempotency-Key", "tamanho deve ser de 8 a 128")
    return valor


def corpo_canonico_hash(dados: Any) -> str:
    import hashlib

    bruto = json.dumps(
        dados,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(bruto).hexdigest()
