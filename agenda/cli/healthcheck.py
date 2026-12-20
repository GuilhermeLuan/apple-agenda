"""CLI `python -m agenda.cli.healthcheck`: roda uma verificação ativa de saúde."""

from __future__ import annotations

import json
import sys

from agenda.config import load_settings
from agenda.errors import ConfigError
from agenda.handlers.health import verificar_saude


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"configuração inválida: {exc}", file=sys.stderr)
        return 2
    estado = verificar_saude(settings)
    degradado = any(
        (estado.get(chave) or {}).get("status") != "ok"
        for chave in ("apple_credential", "caldav")
    )
    print(json.dumps({"status": "degraded" if degradado else "ok", "checks": {
        "apple_credential": estado.get("apple_credential"),
        "caldav": estado.get("caldav"),
    }}, ensure_ascii=False))
    return 1 if degradado else 0


if __name__ == "__main__":
    sys.exit(main())
