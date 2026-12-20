"""CLI de backup cifrado/restauração (DS5: política cifrada)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agenda.backup import BackupError, criar_backup_cifrado, restaurar_backup_cifrado
from agenda.errors import ConfigError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agenda.cli.backup")
    sub = parser.add_subparsers(dest="comando", required=True)
    criar = sub.add_parser("criar")
    criar.add_argument("--db", required=True, type=Path)
    criar.add_argument("--destino", required=True, type=Path)
    criar.add_argument("--chave", required=True, type=Path)
    restaurar = sub.add_parser("restaurar")
    restaurar.add_argument("--origem", required=True, type=Path)
    restaurar.add_argument("--destino", required=True, type=Path)
    restaurar.add_argument("--chave", required=True, type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.comando == "criar":
            caminho = criar_backup_cifrado(args.db, args.destino, args.chave)
        else:
            caminho = restaurar_backup_cifrado(args.origem, args.destino, args.chave)
    except (BackupError, ConfigError, OSError) as exc:
        print(f"backup: {exc}", file=sys.stderr)
        return 1
    print(f"ok: {caminho}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
