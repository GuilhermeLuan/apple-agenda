"""Fuso: IANA, VTIMEZONE e conversões para/de UTC.

Regras de 03-arquitetura.md §5.5: tudo que sai é aware; hora inexistente (buraco
de DST) desloca para frente; hora ambígua usa a primeira ocorrência (fold=0).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agenda.errors import (
    FUSO_INVALIDO,
    VALIDACAO_FALHOU,
    AppError,
    ValidationError,
)

UTC = timezone.utc
FUSO_PADRAO = "America/Sao_Paulo"


class FusoInvalido(AppError):
    """422 FUSO_INVALIDO (o catálogo define o status; AppError puro seria 500)."""

    status = 422
    code = FUSO_INVALIDO


def resolver_fuso(tzid, vtimezone=None) -> tzinfo | None:
    """Resolve um TZID para tzinfo.

    Ordem: UTC/Z, IANA no sistema, offset do VTIMEZONE quando presente.
    TZID vazio devolve None; desconhecido sem VTIMEZONE levanta 422.
    """
    if tzid is None:
        return None
    nome = str(tzid).strip()
    if not nome:
        return None
    if nome.upper() in {"UTC", "GMT", "Z", "ETC/UTC"}:
        return ZoneInfo("UTC")

    for candidato in (nome, nome.lstrip("/")):
        try:
            return ZoneInfo(candidato)
        except (ZoneInfoNotFoundError, ValueError):
            pass

    bloco = _vtimezone_correspondente(vtimezone, nome)
    if bloco is not None:
        try:
            convertido = bloco.to_tz()
        except Exception:  # VTIMEZONE malformado: cai no erro do catálogo
            convertido = None
        if convertido is not None:
            return convertido

    raise FusoInvalido(details={"tzid": nome})


def para_utc(dt: datetime | date, fuso=None) -> datetime:
    """Converte para UTC. Data pura vira 00:00 no fuso informado (UTC se ausente)."""
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            tz = _tz(fuso)
            if tz is None:
                raise FusoInvalido(details={"tzid": str(fuso)})
            return localizar(dt, tz).astimezone(UTC)
        return dt.astimezone(UTC)
    if isinstance(dt, date):
        tz = _tz(fuso) or UTC
        return datetime.combine(dt, time(0, 0), tzinfo=tz).astimezone(UTC)
    raise ValidationError(VALIDACAO_FALHOU, message="Valor de data inválido.")


def para_fuso(dt: datetime, fuso, campo: str = "data") -> datetime:
    """Converte um datetime aware para o fuso pedido. Nunca devolve data ingênua."""
    tz = _tz(fuso)
    if tz is None:
        raise FusoInvalido(details={"tzid": str(fuso)})
    if not isinstance(dt, datetime):
        raise ValidationError(
            VALIDACAO_FALHOU,
            message=f"{campo} precisa de data e hora com fuso.",
        )
    if dt.tzinfo is None:
        raise ValidationError(VALIDACAO_FALHOU, message=f"{campo} sem fuso.")
    return dt.astimezone(tz)


def como_tz(valor, vtimezone=None) -> tzinfo | None:
    """Aceita tzinfo, nome IANA ou None e devolve tzinfo."""
    if valor is None:
        return None
    if isinstance(valor, tzinfo):
        return valor
    return resolver_fuso(valor, vtimezone)


def _tz(valor) -> tzinfo | None:
    if isinstance(valor, tzinfo):
        return valor
    if valor is None:
        return None
    return resolver_fuso(valor)


def localizar(naive: datetime, tz: tzinfo) -> datetime:
    """Interpreta hora local: buraco de DST desloca para frente, ambígua usa fold=0."""
    candidato = naive.replace(tzinfo=tz, fold=0)
    volta = candidato.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
    if volta != naive:
        return volta.replace(tzinfo=tz, fold=0)
    return candidato


def _vtimezone_correspondente(vtimezone, nome: str):
    """Acha o VTIMEZONE cujo TZID combina com o nome (ou o único existente)."""
    if vtimezone is None:
        return None
    blocos: list = []
    if hasattr(vtimezone, "walk"):
        blocos = list(vtimezone.walk("VTIMEZONE"))
    elif getattr(vtimezone, "name", "").upper() == "VTIMEZONE":
        blocos = [vtimezone]
    if not blocos:
        return None
    alvo = nome.lstrip("/").lower()
    for bloco in blocos:
        if str(bloco.get("TZID", "")).strip().lstrip("/").lower() == alvo:
            return bloco
    return blocos[0] if len(blocos) == 1 else None


def mais_um_dia(dt: datetime) -> datetime:
    """Avança um dia preservando o fuso (usado no fim implícito de dia inteiro)."""
    return dt + timedelta(days=1)
