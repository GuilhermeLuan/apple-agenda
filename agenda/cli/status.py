"""CLI simples de leitura para operação: banco, último sync, log e erros."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from agenda import metrics
from agenda.config import load_settings
from agenda.errors import ConfigError
from agenda.storage.db import connect


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"configuração inválida: {exc}", file=sys.stderr)
        return 2
    conn = connect(settings.db_path)
    try:
        tamanho_banco = Path(settings.db_path).stat().st_size if Path(settings.db_path).exists() else 0
        ultimo_sync = conn.execute("SELECT MAX(sincronizado_em) FROM calendars").fetchone()[0]
        escritas = conn.execute("SELECT COUNT(*) FROM audit_log WHERE categoria='escrita'").fetchone()[0]
        leituras = conn.execute("SELECT COUNT(*) FROM audit_log WHERE categoria='leitura'").fetchone()[0]
    finally:
        conn.close()
    log = Path(settings.logs_dir) / "app.log"
    idade_log = int(time.time() - log.stat().st_mtime) if log.exists() else None
    print(json.dumps({
        "database_bytes": tamanho_banco,
        "last_calendar_sync": ultimo_sync,
        "audit_writes": escritas,
        "audit_reads": leituras,
        "log_age_seconds": idade_log,
        "errors_by_code": metrics.snapshot(),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
