"""Sincronização incremental do calendário por diferença de etag (03 §5.2).

Regras que este módulo garante:

- nunca envia `time-range` (quem fala com a Apple é `agenda.caldav`);
- compara o `PROPFIND` com o cache e baixa só o que mudou;
- recurso que sumiu da Apple sai do banco; recurso igual não é tocado;
- falha de parse é **por recurso**: grava o `.ics` cru, conta em
  `recursos_com_erro` e segue. A leitura por id acha o recurso e devolve 422,
  nunca 404 mentiroso (a decisão fica no handler, o dado fica aqui);
- `forcar=True` ignora o cache e baixa tudo, sem duplicar linha.

Nada de escrita na Apple nesta issue.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass, field

from agenda import caldav
from agenda.caldav import RecursoRemoto
from agenda.config import Settings
from agenda.errors import CALENDARIO_NAO_ENCONTRADO, AppError, NotFound
from agenda.ics import parse_eventos
from agenda.storage.repo import CalendarsRepo, ResourcesRepo

log = logging.getLogger("agenda.sync")
log.addHandler(logging.NullHandler())

_AUSENTE = object()


@dataclass(frozen=True)
class ResultadoSync:
    """Contagem de uma passada de sincronização e o tempo que ela levou."""

    calendar_id: str
    novos: int = 0
    atualizados: int = 0
    removidos: int = 0
    inalterados: int = 0
    recursos_com_erro: int = 0
    duracao_ms: float = 0.0
    total_remoto: int = field(default=0)

    @property
    def duracao_s(self) -> float:
        return self.duracao_ms / 1000.0


def sincronizar(
    conn: sqlite3.Connection,
    settings: Settings,
    calendar_href: str,
    *,
    forcar: bool = False,
) -> ResultadoSync:
    """Uma passada incremental no calendário `calendar_href`."""
    inicio = time.monotonic()

    calendario = CalendarsRepo.get_por_href(conn, calendar_href)
    if calendario is None:
        raise NotFound(CALENDARIO_NAO_ENCONTRADO, details={"calendar_href": calendar_href})

    calendar_id = calendario["calendar_id"]
    kind = "VTODO" if calendario["tipo"] == "reminders" else "VEVENT"

    remotos = _remotos_unicos(caldav.propfind_recursos(settings, conn, calendar_href))
    atuais = {
        linha["href"]: linha["etag"]
        for linha in ResourcesRepo.list_hrefs_e_etags(conn, calendar_id)
    }

    mudados = [
        remoto
        for remoto in remotos.values()
        if forcar or atuais.get(remoto.href, _AUSENTE) != remoto.etag
    ]

    baixados = (
        caldav.multiget(
            settings,
            conn,
            calendar_href,
            [remoto.href for remoto in mudados],
        )
        if mudados
        else []
    )
    por_href = {recurso.href: recurso for recurso in baixados}

    novos = atualizados = erros = 0
    linhas: list[dict] = []
    for remoto in mudados:
        baixado = por_href.get(remoto.href)
        if baixado is None or not baixado.raw:
            # A Apple não devolveu o corpo pedido: não inventa nem apaga.
            erros += 1
            log.warning("multiget sem corpo href=%s calendar_id=%s", remoto.href, calendar_id)
            continue

        uid, recorrente, falhou = _analisar(kind, baixado.raw)
        if falhou:
            erros += 1
            log.warning("ics com erro de parse href=%s calendar_id=%s", remoto.href, calendar_id)

        linhas.append(
            {
                "calendar_id": calendar_id,
                "href": remoto.href,
                "kind": kind,
                "raw_ics": baixado.raw,
                "uid": uid,
                "etag": baixado.etag if baixado.etag is not None else remoto.etag,
                "eh_recorrente": recorrente,
            }
        )
        if atuais.get(remoto.href, _AUSENTE) is _AUSENTE:
            novos += 1
        else:
            atualizados += 1

    if linhas:
        ResourcesRepo.upsert_muitos(conn, linhas)

    removidos = ResourcesRepo.delete_recursos_fora(conn, calendar_id, list(remotos))

    duracao_ms = (time.monotonic() - inicio) * 1000.0
    return ResultadoSync(
        calendar_id=calendar_id,
        novos=novos,
        atualizados=atualizados,
        removidos=removidos,
        inalterados=len(remotos) - len(mudados),
        recursos_com_erro=erros,
        duracao_ms=round(duracao_ms, 3),
        total_remoto=len(remotos),
    )


def _remotos_unicos(remotos: list[RecursoRemoto]) -> dict[str, RecursoRemoto]:
    """PROPFIND pode repetir um href; o primeiro vence e a ordem é preservada."""
    unicos: dict[str, RecursoRemoto] = {}
    for remoto in remotos:
        unicos.setdefault(remoto.href, remoto)
    return unicos


def _analisar(kind: str, raw: bytes) -> tuple[str | None, bool, bool]:
    """Devolve (uid, eh_recorrente, falhou_no_parse).

    `eh_recorrente` é recalculado a cada gravação: série que ganhou override
    (ou perdeu) muda de valor sem tocar no href. VTODO fica para a INI-15.
    """
    if kind != "VEVENT":
        return None, False, False
    try:
        eventos = parse_eventos(raw)
    except AppError:
        return None, False, True
    uid = eventos[0].uid if eventos else None
    recorrente = len(eventos) > 1 or any(evento.rrule for evento in eventos)
    return uid, recorrente, False
