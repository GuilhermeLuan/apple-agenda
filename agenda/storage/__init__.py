"""Persistência em SQLite: conexão, migração e backup."""

from agenda.storage.purge import RETENCOES, ResultadoPurge, purgar
from agenda.storage.db import (
    MIGRATIONS_DIR,
    SchemaError,
    SchemaMaisNovoError,
    backup,
    connect,
    current_version,
    init_db,
    rollback_to,
)

__all__ = [
    "MIGRATIONS_DIR",
    "RETENCOES",
    "ResultadoPurge",
    "purgar",
    "SchemaError",
    "SchemaMaisNovoError",
    "backup",
    "connect",
    "current_version",
    "init_db",
    "rollback_to",
]
