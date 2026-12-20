"""GET /v1/health — saúde do serviço com último resultado em cache (04 §4.1).

O endpoint nunca chama a Apple: lê o último resultado da verificação ativa
(thread de 5 min no boot ou CLI `agenda.cli.healthcheck`). O banco é conferido
de fato em modo somente leitura.
"""

from __future__ import annotations

import copy
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agenda import __version__
from agenda.errors import BANCO_INDISPONIVEL, AppError
from agenda.router import RequestContext
from agenda.storage.db import current_version

log = logging.getLogger("agenda.saude")
log.addHandler(logging.NullHandler())

NAO_VERIFICADO = "unknown"
MOTIVO_F10 = "Verificação ativa ainda não executou"
ALERTA_LIMITE_S = 15 * 60

_LOCK = threading.Lock()
_ESTADOS: dict[str, dict[str, Any]] = {}


class BancoIndisponivel(AppError):
    """503 BANCO_INDISPONIVEL (AppError puro seria 500)."""

    status = 503
    code = BANCO_INDISPONIVEL


def _agora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _chave(settings) -> str:
    return str(Path(settings.db_path))


def limpar_estados() -> None:
    """Só para testes."""
    with _LOCK:
        _ESTADOS.clear()


def estado_inicial() -> dict[str, Any]:
    return {
        "apple_credential": {"status": NAO_VERIFICADO},
        "caldav": {"status": NAO_VERIFICADO},
    }


def obter_estado(settings) -> dict[str, Any]:
    with _LOCK:
        estado = _ESTADOS.get(_chave(settings))
        return copy.deepcopy(estado) if estado else estado_inicial()


def definir_estado(settings, estado: dict[str, Any]) -> None:
    """Injeta um estado (usado por testes e pela verificação)."""
    base = estado_inicial()
    base.update(copy.deepcopy(estado))
    with _LOCK:
        anterior = _ESTADOS.get(_chave(settings)) or {}
        if "_alerta" in anterior:
            base["_alerta"] = anterior["_alerta"]
        _ESTADOS[_chave(settings)] = base


def verificar_saude(settings) -> dict[str, Any]:
    """Executa uma verificação ativa e guarda o resultado em memória."""
    from agenda import caldav
    from agenda.caldav import AppleIndisponivel, CredencialAppleInvalida
    from agenda.storage.db import connect
    from agenda.storage.repo import ShardRepo

    inicio = time.monotonic()
    agora = _agora()
    novo = estado_inicial()
    conexao = None
    try:
        conexao = connect(settings.db_path)
        caldav.propfind_calendarios(settings, conexao)
        latencia = int((time.monotonic() - inicio) * 1000)
        linha = ShardRepo.get_shard(conexao)
        shard = str(linha["host"]) if linha is not None else None
        novo = {
            "apple_credential": {
                "status": "ok",
                "checked_at": agora,
            },
            "caldav": {
                "status": "ok",
                "shard": shard,
                "latency_ms": latencia,
            },
        }
    except CredencialAppleInvalida:
        novo = {
            "apple_credential": {
                "status": "error",
                "message": "Credencial recusada pela Apple",
                "checked_at": agora,
            },
            "caldav": {
                "status": "error",
                "message": "Credencial recusada pela Apple",
            },
        }
    except AppleIndisponivel:
        novo = {
            "apple_credential": {
                "status": "error",
                "message": "Sem conexão com a Apple",
                "checked_at": agora,
            },
            "caldav": {
                "status": "error",
                "message": "Sem conexão com o shard",
            },
        }
    except Exception as exc:  # nunca expor detalhe/segredo no estado
        log.warning("verificação de saúde falhou: %s", type(exc).__name__)
        novo = {
            "apple_credential": {
                "status": "error",
                "message": "Falha ao verificar a credencial",
                "checked_at": agora,
            },
            "caldav": {
                "status": "error",
                "message": "Falha ao verificar o CalDAV",
            },
        }
    finally:
        if conexao is not None:
            conexao.close()

    definir_estado(settings, novo)
    _avaliar_alerta(settings, novo)
    return obter_estado(settings)


def _avaliar_alerta(settings, estado: dict[str, Any]) -> None:
    """Loga alerta único quando a saúde fica degradada por mais de 15 min."""
    chave = _chave(settings)
    agora = time.monotonic()
    degradado = any(
        item.get("status") == "error"
        for item in (estado.get("apple_credential") or {}, estado.get("caldav") or {})
    )
    with _LOCK:
        meta = _ESTADOS.setdefault(
            chave, {**estado_inicial(), "_alerta": {"desde": None, "avisado": False}}
        )
        alerta = meta.setdefault("_alerta", {"desde": None, "avisado": False})
        if not degradado:
            alerta["desde"] = None
            alerta["avisado"] = False
            return
        if alerta["desde"] is None:
            alerta["desde"] = agora
        if not alerta["avisado"] and agora - alerta["desde"] >= ALERTA_LIMITE_S:
            alerta["avisado"] = True
            deve_avisar = True
        else:
            deve_avisar = False
    if deve_avisar:
        motivo = (
            (estado.get("apple_credential") or {}).get("message")
            or (estado.get("caldav") or {}).get("message")
            or "saúde degradada"
        )
        log.error(
            "alerta: saúde degradada há mais de 15 min (%s); avise o OpenBot",
            motivo,
        )


def avaliar_alerta_agora(settings, estado: dict[str, Any], agora: float) -> bool:
    """Versão determinística para teste: devolve True se o alerta disparou."""
    chave = _chave(settings)
    degradado = any(
        item.get("status") == "error"
        for item in (estado.get("apple_credential") or {}, estado.get("caldav") or {})
    )
    with _LOCK:
        meta = _ESTADOS.setdefault(
            chave, {**estado_inicial(), "_alerta": {"desde": None, "avisado": False}}
        )
        alerta = meta.setdefault("_alerta", {"desde": None, "avisado": False})
        if not degradado:
            alerta["desde"] = None
            alerta["avisado"] = False
            return False
        if alerta["desde"] is None:
            alerta["desde"] = agora
        if not alerta["avisado"] and agora - alerta["desde"] >= ALERTA_LIMITE_S:
            alerta["avisado"] = True
            motivo = (
                (estado.get("apple_credential") or {}).get("message")
                or (estado.get("caldav") or {}).get("message")
                or "saúde degradada"
            )
            log.error(
                "alerta: saúde degradada há mais de 15 min (%s); avise o OpenBot",
                motivo,
            )
            return True
    return False


def _checar_banco(settings) -> None:
    """Abre o banco em mode=ro e exige schema_version >= 1."""
    caminho = Path(settings.db_path)
    memoria = str(caminho) == ":memory:"
    if not memoria and not caminho.is_file():
        raise BancoIndisponivel()

    if memoria:
        try:
            con = sqlite3.connect(caminho, timeout=1)
        except sqlite3.Error as exc:
            raise BancoIndisponivel() from exc
    else:
        try:
            con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True, timeout=1)
        except sqlite3.Error as exc:
            raise BancoIndisponivel() from exc

    try:
        if current_version(con) < 1:
            raise BancoIndisponivel()
        con.execute("SELECT 1").fetchone()
    except sqlite3.Error as exc:
        raise BancoIndisponivel() from exc
    finally:
        con.close()


def health(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    _checar_banco(ctx.settings)
    estado = obter_estado(ctx.settings)
    apple = dict(estado.get("apple_credential") or {"status": NAO_VERIFICADO})
    caldav = dict(estado.get("caldav") or {"status": NAO_VERIFICADO})
    if apple.get("status") == NAO_VERIFICADO:
        apple["message"] = MOTIVO_F10
    if caldav.get("status") == NAO_VERIFICADO:
        caldav["message"] = MOTIVO_F10
    checks = {"database": {"status": "ok"}, "apple_credential": apple, "caldav": caldav}
    degradado = any(
        item.get("status") == "error" for item in (apple, caldav)
    )
    return 200, {
        "status": "degraded" if degradado else "ok",
        "version": __version__,
        "server_time": _agora(),
        "checks": checks,
    }
