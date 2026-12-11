"""Testes da checagem de permissão do arquivo de segredo (S02)."""

from __future__ import annotations

import os

import pytest

from agenda.errors import ConfigError
from agenda.segredo import checar_permissao_arquivo


@pytest.fixture(autouse=True)
def _umask_077():
    """Umask explícito: o teste não depende do umask do processo pytest."""
    anterior = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(anterior)


def _criar_segredo(
    tmp_path, modo_arquivo: int = 0o600, modo_diretorio: int = 0o700
):
    pasta = tmp_path / "etc-apple-agenda"
    pasta.mkdir()
    os.chmod(pasta, modo_diretorio)
    arquivo = pasta / "apple.env"
    arquivo.write_text("APPLE_APP_PASSWORD=canario-nao-logar\n", encoding="utf-8")
    os.chmod(arquivo, modo_arquivo)
    return arquivo


def _assert_sem_vazamento(erro: ConfigError, arquivo) -> None:
    texto = str(erro)
    assert str(arquivo) not in texto
    assert str(arquivo.parent) not in texto
    assert arquivo.name not in texto
    assert "canario-nao-logar" not in texto


def test_arquivo_600_em_diretorio_700_passa(tmp_path):
    checar_permissao_arquivo(_criar_segredo(tmp_path))


@pytest.mark.parametrize("modo", [0o644, 0o640, 0o604, 0o660])
def test_arquivo_com_grupo_ou_outros_falha(tmp_path, modo):
    arquivo = _criar_segredo(tmp_path, modo_arquivo=modo)

    with pytest.raises(ConfigError) as exc:
        checar_permissao_arquivo(arquivo)

    assert "600" in str(exc.value)
    _assert_sem_vazamento(exc.value, arquivo)


def test_diretorio_755_falha(tmp_path):
    arquivo = _criar_segredo(tmp_path, modo_diretorio=0o755)

    with pytest.raises(ConfigError) as exc:
        checar_permissao_arquivo(arquivo)

    assert "700" in str(exc.value)
    _assert_sem_vazamento(exc.value, arquivo)


def test_arquivo_ausente_falha_sem_vazar_caminho(tmp_path):
    arquivo = tmp_path / "nao-existe" / "apple.env"

    with pytest.raises(ConfigError) as exc:
        checar_permissao_arquivo(arquivo)

    _assert_sem_vazamento(exc.value, arquivo)


def test_diretorio_no_lugar_do_arquivo_falha(tmp_path):
    pasta = tmp_path / "segredo"
    pasta.mkdir()
    os.chmod(pasta, 0o700)

    with pytest.raises(ConfigError):
        checar_permissao_arquivo(pasta)
