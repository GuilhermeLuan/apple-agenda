"""Backup cifrado do SQLite e restauração conferida (DS5 aprovada: cifrado).

O backup usa `agenda.storage.db.backup` (Connection.backup + quick_check),
depois cifra com `openssl enc` (AES-256-CBC + PBKDF2), usando arquivo de chave
600 fora do backup. O arquivo decifrado temporário é sempre removido.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from pathlib import Path

from agenda.errors import ConfigError
from agenda.storage.db import SchemaError, backup as backup_sqlite, connect, init_db, protege_arquivos


class BackupError(RuntimeError):
    """Falha no backup/restauração; nunca carrega conteúdo do banco."""


def _validar_chave(chave: Path) -> Path:
    caminho = Path(chave)
    try:
        info = caminho.stat()
    except OSError:
        raise ConfigError("Arquivo de chave de backup ausente ou inacessível.") from None
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError("A chave de backup deve ser um arquivo regular.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ConfigError("Permissão insegura na chave de backup; use modo 600.")
    if info.st_size < 16:
        raise ConfigError("Arquivo de chave de backup vazio ou curto demais.")
    return caminho


def _openssl(args: list[str]) -> None:
    proc = subprocess.run(
        ["openssl", *args],
        capture_output=True,
        check=False,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
    )
    if proc.returncode != 0:
        raise BackupError("openssl recusou a operação de backup")


def criar_backup_cifrado(
    db_path: str | Path,
    destino: str | Path,
    chave: str | Path,
) -> Path:
    db = Path(db_path)
    saida = Path(destino)
    arquivo_chave = _validar_chave(Path(chave))
    if not db.is_file():
        raise BackupError("Banco de origem não encontrado.")
    if saida.exists():
        raise BackupError("Backup recusa sobrescrever destino existente.")
    saida.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="agenda-backup-") as tmp:
        os.chmod(tmp, 0o700)
        plano = Path(tmp) / "plano.db"
        conn = connect(db)
        try:
            backup_sqlite(conn, plano)
        finally:
            conn.close()
        os.chmod(plano, 0o600)
        _openssl([
            "enc", "-aes-256-cbc", "-salt", "-pbkdf2", "-iter", "200000",
            "-md", "sha256", "-in", str(plano), "-out", str(saida),
            "-pass", f"file:{arquivo_chave}",
        ])
        os.chmod(saida, 0o600)
    return saida


def restaurar_backup_cifrado(
    origem: str | Path,
    destino: str | Path,
    chave: str | Path,
) -> Path:
    entrada = Path(origem)
    saida = Path(destino)
    arquivo_chave = _validar_chave(Path(chave))
    if not entrada.is_file():
        raise BackupError("Backup cifrado não encontrado.")
    if saida.exists():
        raise BackupError("Restauração recusa sobrescrever destino existente.")
    saida.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="agenda-restore-") as tmp:
        os.chmod(tmp, 0o700)
        plano = Path(tmp) / "restaurado.db"
        _openssl([
            "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
            "-md", "sha256", "-in", str(entrada), "-out", str(plano),
            "-pass", f"file:{arquivo_chave}",
        ])
        try:
            copia = sqlite3.connect(str(plano))
            try:
                resultado = copia.execute("PRAGMA quick_check").fetchone()[0]
                versao = copia.execute(
                    "SELECT MAX(versao) FROM schema_version"
                ).fetchone()[0]
                if resultado != "ok" or not versao:
                    raise SchemaError("backup restaurado falhou no quick_check ou sem esquema")
            finally:
                copia.close()
            shutil.move(str(plano), str(saida))
            protege_arquivos(saida)
        finally:
            if plano.exists():
                try:
                    os.chmod(plano, 0o600)
                except OSError:
                    pass
                plano.unlink(missing_ok=True)
    return saida
