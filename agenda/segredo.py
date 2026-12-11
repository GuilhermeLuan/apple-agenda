"""Checagem de permissão de arquivos de segredo (S02).

Não abre, não lê e não registra o conteúdo. As mensagens não carregam o
caminho completo nem o conteúdo, para não vazar localização em log.
"""

from __future__ import annotations

import stat
from pathlib import Path

from agenda.errors import ConfigError

_MODO_ARQUIVO = 0o600
_MODO_DIRETORIO = 0o700


def checar_permissao_arquivo(caminho: str | Path) -> None:
    """Exige arquivo regular 600 e diretório pai 700; falha fechada.

    Levanta `ConfigError` sem citar o caminho ou o conteúdo do segredo. O
    chamador deve abortar o boot, nunca apenas registrar um aviso.
    """
    arquivo = Path(caminho)

    try:
        info_arquivo = arquivo.stat()
        info_diretorio = arquivo.parent.stat()
    except OSError:
        raise ConfigError(
            "Arquivo de segredo ausente ou inacessível; "
            "use arquivo 600 em diretório 700."
        ) from None

    if not stat.S_ISREG(info_arquivo.st_mode):
        raise ConfigError("O segredo deve ser um arquivo regular com modo 600.")
    if stat.S_IMODE(info_arquivo.st_mode) != _MODO_ARQUIVO:
        raise ConfigError(
            "Permissão insegura no arquivo de segredo; use modo 600."
        )
    if not stat.S_ISDIR(info_diretorio.st_mode):
        raise ConfigError("O segredo deve estar em um diretório com modo 700.")
    if stat.S_IMODE(info_diretorio.st_mode) != _MODO_DIRETORIO:
        raise ConfigError(
            "Permissão insegura no diretório do segredo; use modo 700."
        )
