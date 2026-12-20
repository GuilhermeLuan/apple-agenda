"""CLI local de tokens: emitir, listar e revogar.

Uso:
    python -m agenda.cli.tokens emitir --agente front --escopo events:pessoal:read
    python -m agenda.cli.tokens emitir --agente openbot --preset escrita --todos
    python -m agenda.cli.tokens listar
    python -m agenda.cli.tokens revogar --token-id <uuid>

Presets (`leitura`, `escrita`, `exclusao`) expandem para escopos concretos
(`<recurso>:<alias>:<ação>`); `--todos` aplica o preset a todos os aliases.
Não existe curinga armazenado no token (`*` continua proibido).

O token em claro aparece apenas na saída de `emitir`. Nada é gravado em log.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from agenda.tokens import (
    ALIASES,
    DIAS_PADRAO,
    TokenEmitido,
    emitir,
    listar,
    preset,
    revogar,
)

_DB_PADRAO = "data/agenda.db"


class _ErroCli(Exception):
    """Falha esperada do CLI, sem stack trace e sem segredo na mensagem."""


def _db_padrao() -> str:
    return os.environ.get("AGENDA_DB_PATH", _DB_PADRAO) or _DB_PADRAO


def _abrir(caminho: str) -> sqlite3.Connection:
    arquivo = Path(caminho).expanduser()
    if not arquivo.is_file():
        raise _ErroCli(f"banco não encontrado: {arquivo}")

    try:
        conn = sqlite3.connect(arquivo.resolve().as_uri() + "?mode=rw", uri=True)
    except sqlite3.Error as exc:
        raise _ErroCli(f"não foi possível abrir o banco: {exc}") from exc

    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        faltando = [
            tabela
            for tabela in ("tokens", "audit_log")
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                (tabela,),
            ).fetchone()
            is None
        ]
    except sqlite3.Error as exc:
        conn.close()
        raise _ErroCli(f"banco inválido: {exc}") from exc

    if faltando:
        conn.close()
        raise _ErroCli(
            "banco sem a tabela "
            + ", ".join(faltando)
            + "; aplique a migração 001 antes de emitir."
        )
    return conn


def _resolver_escopos(args: argparse.Namespace) -> list[str]:
    """Combina `--escopo` com presets expandidos em escopos concretos."""
    escopos = list(getattr(args, "escopos", None) or [])
    nomes_preset = list(getattr(args, "presets", None) or [])
    aliases = list(getattr(args, "aliases", None) or [])
    todos = bool(getattr(args, "todos", False))

    if nomes_preset:
        selecionados: list[str] = []
        if todos:
            selecionados.extend(ALIASES)
        for alias in aliases:
            if alias not in selecionados:
                selecionados.append(alias)
        if not selecionados:
            raise ValueError(
                "use --alias <alias> (repetível) ou --todos junto com --preset."
            )
        for nome in nomes_preset:
            escopos.extend(preset(nome, selecionados))
    elif aliases or todos:
        raise ValueError("--alias e --todos só valem junto com --preset.")

    if not escopos:
        raise ValueError(
            "informe --escopo, ou --preset com --alias/--todos."
        )
    return escopos


def _cmd_emitir(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    emitido: TokenEmitido = emitir(
        conn,
        args.agente,
        _resolver_escopos(args),
        dias=args.dias,
        operador=args.operador,
    )
    print(f"token_id: {emitido.token_id}")
    print(f"agente: {emitido.agente}")
    print(f"escopos: {', '.join(emitido.escopos)}")
    print(f"expira_em: {emitido.expira_em}")
    print()
    print("Token (exibido uma vez; guarde em arquivo com modo 600):")
    print(emitido.token)
    return 0


def _cmd_listar(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    tokens = listar(conn)
    if not tokens:
        print("nenhum token emitido.")
        return 0

    print(
        "token_id\tprefixo\tagente\tescopos\tcriado_em\texpira_em\t"
        "revogado_em\tultimo_uso_em\tativo"
    )
    for token in tokens:
        escopos = ",".join(
            escopo for escopo in token["escopos"] if isinstance(escopo, str)
        )
        print(
            "\t".join(
                [
                    token["token_id"],
                    token["prefixo"],
                    token["agente"],
                    escopos,
                    token["criado_em"] or "-",
                    token["expira_em"] or "-",
                    token["revogado_em"] or "-",
                    token["ultimo_uso_em"] or "-",
                    "sim" if token["ativo"] else "nao",
                ]
            )
        )
    return 0


def _cmd_revogar(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    if revogar(conn, args.token_id):
        print(f"revogado: {args.token_id.strip()}")
        return 0
    print(
        f"nada a revogar: {args.token_id.strip()} "
        "(inexistente ou já revogado)",
        file=sys.stderr,
    )
    return 1


def criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agenda.cli.tokens",
        description="Emite, lista e revoga tokens de agente da API de agenda.",
    )
    subcomandos = parser.add_subparsers(dest="comando", required=True)

    emitir_parser = subcomandos.add_parser(
        "emitir",
        help="emite um token e mostra o valor em claro uma única vez",
    )
    emitir_parser.add_argument(
        "--db", default=_db_padrao(), help="caminho do banco SQLite"
    )
    emitir_parser.add_argument("--agente", required=True, help="nome do agente")
    emitir_parser.add_argument(
        "--escopo",
        action="append",
        default=[],
        dest="escopos",
        metavar="ESCOPO",
        help="ex.: events:pessoal:read (repita para mais de um)",
    )
    emitir_parser.add_argument(
        "--preset",
        action="append",
        choices=("leitura", "escrita", "exclusao"),
        dest="presets",
        metavar="NOME",
        help="leitura, escrita (sem delete) ou exclusao (delete + read); use com --alias ou --todos",
    )
    emitir_parser.add_argument(
        "--alias",
        action="append",
        default=[],
        dest="aliases",
        metavar="ALIAS",
        help="alias de calendário/lista para o preset (repetível): "
        + ", ".join(ALIASES),
    )
    emitir_parser.add_argument(
        "--todos",
        action="store_true",
        help="aplica o preset a todos os aliases canônicos",
    )
    emitir_parser.add_argument(
        "--dias",
        type=int,
        default=DIAS_PADRAO,
        help=f"validade em dias (1 a 180; padrão {DIAS_PADRAO})",
    )
    emitir_parser.add_argument(
        "--operador",
        action="store_true",
        help="permite o escopo audit:read (token de operador)",
    )
    emitir_parser.set_defaults(funcao=_cmd_emitir)

    listar_parser = subcomandos.add_parser(
        "listar", help="lista tokens sem revelar hash nem valor"
    )
    listar_parser.add_argument(
        "--db", default=_db_padrao(), help="caminho do banco SQLite"
    )
    listar_parser.set_defaults(funcao=_cmd_listar)

    revogar_parser = subcomandos.add_parser(
        "revogar", help="revoga um token; efeito imediato"
    )
    revogar_parser.add_argument(
        "--db", default=_db_padrao(), help="caminho do banco SQLite"
    )
    revogar_parser.add_argument(
        "--token-id", required=True, dest="token_id", help="UUID do token"
    )
    revogar_parser.set_defaults(funcao=_cmd_revogar)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = criar_parser()
    args = parser.parse_args(argv)

    try:
        conn = _abrir(args.db)
    except _ErroCli as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 1

    try:
        return args.funcao(conn, args)
    except ValueError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        print(f"erro de banco: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
