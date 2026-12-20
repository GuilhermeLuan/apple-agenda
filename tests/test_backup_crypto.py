"""Backup cifrado e restauração (DS5: política cifrada)."""

from __future__ import annotations

import os
import stat

import pytest

from agenda.backup import BackupError, criar_backup_cifrado, restaurar_backup_cifrado
from agenda.errors import ConfigError
from agenda.storage.db import connect, init_db


def _preparar(tmp_path):
    db = tmp_path / "agenda.db"
    conn = connect(db)
    init_db(conn)
    conn.execute(
        "INSERT INTO calendars (calendar_id, href, nome, tipo, sincronizado_em) "
        "VALUES ('cal_1', '/cal/', 'Pessoal', 'calendar', '2026-12-11T12:00:00Z')"
    )
    conn.execute(
        "INSERT INTO audit_log (ts, categoria, acao, antes, resultado) "
        "VALUES ('2026-12-11T12:00:00Z', 'escrita', 'event.create', "
        "'{\"title\":\"DADO-PESSOAL-CANARIO\"}', 'success')"
    )
    conn.close()
    chave = tmp_path / "backup.key"
    chave.write_bytes(os.urandom(32))
    os.chmod(chave, 0o600)
    return db, chave


def test_backup_cifrado_nao_expoe_sqlite_nem_dado_e_restaura(tmp_path):
    db, chave = _preparar(tmp_path)
    cifrado = tmp_path / "backup-2026-12-19.db.enc"
    criar_backup_cifrado(db, cifrado, chave)
    assert stat.S_IMODE(cifrado.stat().st_mode) == 0o600
    bytes_cifrados = cifrado.read_bytes()
    assert b"SQLite format 3" not in bytes_cifrados
    assert b"DADO-PESSOAL-CANARIO" not in bytes_cifrados
    assert not list(tmp_path.glob("*.db-plano*"))

    restaurado = tmp_path / "restaurado.db"
    restaurar_backup_cifrado(cifrado, restaurado, chave)
    assert stat.S_IMODE(restaurado.stat().st_mode) == 0o600
    conn = connect(restaurado)
    try:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT nome FROM calendars").fetchone()[0] == "Pessoal"
        antes = conn.execute("SELECT antes FROM audit_log").fetchone()[0]
        assert "DADO-PESSOAL-CANARIO" in antes
    finally:
        conn.close()


def test_backup_recusa_sobrescrever_e_chave_insegura(tmp_path):
    db, chave = _preparar(tmp_path)
    cifrado = tmp_path / "b.enc"
    criar_backup_cifrado(db, cifrado, chave)
    with pytest.raises(BackupError):
        criar_backup_cifrado(db, cifrado, chave)
    os.chmod(chave, 0o644)
    with pytest.raises(ConfigError):
        criar_backup_cifrado(db, tmp_path / "c.enc", chave)


def test_restauracao_com_chave_errada_falha_e_nao_cria_destino(tmp_path):
    db, chave = _preparar(tmp_path)
    cifrado = tmp_path / "b.enc"
    criar_backup_cifrado(db, cifrado, chave)
    errada = tmp_path / "errada.key"
    errada.write_bytes(os.urandom(32))
    os.chmod(errada, 0o600)
    destino = tmp_path / "nao-criar.db"
    with pytest.raises(BackupError):
        restaurar_backup_cifrado(cifrado, destino, errada)
    assert not destino.exists()
