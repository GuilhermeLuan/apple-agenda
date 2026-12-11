"""Camada de banco: conexão, migração e backup.

Contrato: `docs/05-dados.md` §3 (DDL), §5 (invariantes), §6 (migração) e
`docs/06-interfaces.md` §6 (assinaturas).
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

_MARCADOR_UP = "-- +migrate up"
_MARCADOR_DOWN = "-- +migrate down"
_NOME_MIGRACAO = re.compile(r"^(\d{3})_[A-Za-z0-9_]+\.sql$")
_APAGA_TABELA = re.compile(
    r"^\s*DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)

# PRAGMA aplicados a cada conexão aberta (05-dados.md §3).
_PRAGMAS = (
    ("journal_mode", "WAL"),
    ("foreign_keys", "ON"),
    ("busy_timeout", "5000"),
    ("synchronous", "FULL"),
    ("trusted_schema", "OFF"),
)


class SchemaError(RuntimeError):
    """Esquema inválido, migração quebrada ou operação recusada com segurança."""


class SchemaMaisNovoError(SchemaError):
    """O arquivo já foi migrado por um código mais novo: falha fechada."""


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Abre o banco com WAL, foreign_keys=ON, busy_timeout=5000, Row.

    `isolation_level=None` deixa o controle de transação explícito no código:
    quem escreve abre `BEGIN IMMEDIATE`/`COMMIT` de propósito.

    O arquivo, o `-wal` e o `-shm` nascem `0600` (03 §6, S23). O `sqlite3` cria
    os três com a permissão padrão do processo, que com `umask 022` é `0644`;
    por isso o `chmod` acontece aqui, e não no instalador.
    """
    caminho = str(db_path)
    arquivo: Path | None = None
    if caminho != ":memory:" and not caminho.startswith("file:"):
        arquivo = Path(caminho).expanduser()
        arquivo.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(caminho, isolation_level=None)
    conn.row_factory = sqlite3.Row
    for pragma, valor in _PRAGMAS:
        conn.execute(f"PRAGMA {pragma} = {valor}")
    if arquivo is not None:
        # o PRAGMA journal_mode=WAL já cria `-wal` e `-shm` nesta conexão
        protege_arquivos(arquivo)
    return conn


def protege_arquivos(caminho: str | Path) -> None:
    """Fecha em `0600` o banco e os auxiliares do WAL que existirem.

    Roda no `connect()` e no fim do `backup()`: sem isso, com `umask 022`,
    `agenda.db`, `agenda.db-wal`, `agenda.db-shm` e o backup saem `0644`.
    """
    base = Path(caminho)
    for alvo in (base, Path(f"{base}-wal"), Path(f"{base}-shm")):
        try:
            os.chmod(alvo, 0o600)
        except FileNotFoundError:
            continue


def current_version(conn: sqlite3.Connection) -> int:
    """Versão do esquema no arquivo; 0 quando o banco ainda está vazio."""
    tem_tabela = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if tem_tabela is None:
        return 0
    linha = conn.execute("SELECT MAX(versao) FROM schema_version").fetchone()
    return int(linha[0] or 0)


def init_db(conn: sqlite3.Connection) -> int:
    """Aplica as migrações pendentes em ordem e devolve a versão final.

    Cada migração roda numa transação própria: falhou, nada daquela versão fica
    gravado. Banco mais novo que o código não sobe (falha fechada).
    """
    arquivos = _arquivos_migracao()
    versao_codigo = max(arquivos)
    versao_banco = current_version(conn)

    if versao_banco > versao_codigo:
        raise SchemaMaisNovoError(
            f"banco na versao {versao_banco}, mas este codigo conhece ate a "
            f"{versao_codigo}: atualize o codigo; nao rebaixe o banco em producao"
        )

    for versao in sorted(v for v in arquivos if v > versao_banco):
        _aplicar(conn, versao, arquivos[versao])

    return current_version(conn)


def rollback_to(conn: sqlite3.Connection, destino: int = 0) -> int:
    """Reverte migrações até `destino`, usando as seções `-- +migrate down`.

    Recusa reverter uma migração que apagaria auditoria com registros: nesse
    caso a saída é restaurar o backup (05-dados.md §6).
    """
    arquivos = _arquivos_migracao()
    versao_banco = current_version(conn)
    if destino < 0:
        raise SchemaError("destino de rollback nao pode ser negativo")
    if destino >= versao_banco:
        return versao_banco

    for versao in sorted((v for v in arquivos if destino < v <= versao_banco), reverse=True):
        _, down = _partes(arquivos[versao])
        _exigir_tabelas_vazias(conn, versao, down)

    for versao in sorted((v for v in arquivos if destino < v <= versao_banco), reverse=True):
        _, down = _partes(arquivos[versao])
        _reverter(conn, versao, down)

    return current_version(conn)


def backup(conn: sqlite3.Connection, destino: str | Path) -> None:
    """Copia o banco em uso para `destino` com `Connection.backup()`.

    Não existe CLI `sqlite3` nesta máquina, e `cp` com WAL pega estado
    inconsistente. O destino é conferido com `PRAGMA quick_check`; falhou, o
    arquivo é removido e a função levanta `SchemaError`.
    """
    destino = Path(destino)
    if destino.exists():
        raise SchemaError(f"backup recusa sobrescrever {destino}")
    destino.parent.mkdir(parents=True, exist_ok=True)

    copia = sqlite3.connect(str(destino))
    try:
        with copia:
            conn.backup(copia)
        resultado = copia.execute("PRAGMA quick_check").fetchone()[0]
        if resultado != "ok":
            raise SchemaError(f"backup corrompido ({resultado}) em {destino}")
        protege_arquivos(destino)
    except BaseException:
        copia.close()
        destino.unlink(missing_ok=True)
        raise
    copia.close()


def _arquivos_migracao() -> dict[int, Path]:
    """Mapa versão -> arquivo, lido de MIGRATIONS_DIR."""
    arquivos: dict[int, Path] = {}
    if not MIGRATIONS_DIR.is_dir():
        raise SchemaError(f"diretorio de migracoes ausente: {MIGRATIONS_DIR}")

    for caminho in sorted(MIGRATIONS_DIR.iterdir()):
        achado = _NOME_MIGRACAO.match(caminho.name)
        if achado is None:
            continue
        versao = int(achado.group(1))
        if versao in arquivos:
            raise SchemaError(f"versao {versao} duplicada em {caminho.name}")
        arquivos[versao] = caminho

    if not arquivos:
        raise SchemaError(f"nenhuma migracao em {MIGRATIONS_DIR}")
    return arquivos


def _partes(caminho: Path) -> tuple[str, str]:
    """Devolve (up, down) de um arquivo de migração."""
    texto = caminho.read_text(encoding="utf-8")
    if _MARCADOR_UP not in texto:
        raise SchemaError(f"{caminho.name}: falta '{_MARCADOR_UP}'")
    if _MARCADOR_DOWN not in texto:
        raise SchemaError(f"{caminho.name}: falta '{_MARCADOR_DOWN}'")
    _, resto = texto.split(_MARCADOR_UP, 1)
    up, down = resto.split(_MARCADOR_DOWN, 1)
    return up.strip(), down.strip()


def _statements(sql: str) -> Iterator[str]:
    """Quebra o script em comandos completos, respeitando BEGIN...END de gatilho."""
    acumulado = ""
    for linha in sql.splitlines(keepends=True):
        acumulado += linha
        if sqlite3.complete_statement(acumulado):
            comando = acumulado.strip()
            if comando:
                yield comando
            acumulado = ""

    resto = acumulado.strip()
    if resto:
        raise SchemaError(f"SQL incompleto no fim do arquivo de migracao: {resto[:80]!r}")


def _aplicar(conn: sqlite3.Connection, versao: int, caminho: Path) -> None:
    up, _ = _partes(caminho)
    _em_transacao(conn, f"migracao {versao:03d}", lambda: _executar(conn, up, versao))


def _reverter(conn: sqlite3.Connection, versao: int, down: str) -> None:
    def reverter() -> None:
        conn.execute("DELETE FROM schema_version WHERE versao = ?", (versao,))
        for comando in _statements(down):
            conn.execute(comando)

    _em_transacao(conn, f"rollback {versao:03d}", reverter)


def _executar(conn: sqlite3.Connection, sql: str, versao: int) -> None:
    for comando in _statements(sql):
        conn.execute(comando)
    conn.execute(
        "INSERT INTO schema_version (versao, aplicado_em) "
        "VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))",
        (versao,),
    )


def _em_transacao(conn: sqlite3.Connection, rotulo: str, acao) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        acao()
    except BaseException as erro:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        if isinstance(erro, sqlite3.Error):
            raise SchemaError(f"{rotulo} falhou: {erro}") from erro
        raise
    else:
        conn.execute("COMMIT")


def _exigir_tabelas_vazias(conn: sqlite3.Connection, versao: int, down: str) -> None:
    """Recusa a volta atrás que apagaria dado real: nesse caso, restaure o backup."""
    for comando in _statements(down):
        achado = _APAGA_TABELA.match(comando)
        if achado is None:
            continue
        tabela = achado.group(1)
        if tabela == "schema_version":
            continue
        existe = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (tabela,)
        ).fetchone()
        if existe is None:
            continue
        total = conn.execute(f'SELECT COUNT(*) FROM "{tabela}"').fetchone()[0]
        if total:
            raise SchemaError(
                f"rollback da {versao:03d} recusado: {tabela} tem {total} registro(s); "
                "restaure o backup em vez de reverter"
            )
