"""Testes de configuração: arquivo de ambiente, precedência e falha fechada.

Existem porque o boot real quebrava com `NameError` e nenhum teste pegava:
os outros testes montavam `Settings` direto e nunca chamavam `load_settings`.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agenda.config import Settings, load_settings
from agenda.errors import ConfigError

AMBIENTE_BASE = {
    "APPLE_ID": "teste@exemplo.com",
    "APPLE_APP_PASSWORD": "senha-falsa-de-teste",
}


def _escrever(arquivo: Path, texto: str, **kw) -> None:
    """Cria o .env em modo 600, como o `segredo.py` exige (o umask padrão dá 644)."""
    arquivo.write_text(texto, **kw)
    arquivo.chmod(0o600)


class LoadSettingsTeste(unittest.TestCase):
    def setUp(self) -> None:
        self.pasta = Path(tempfile.mkdtemp(prefix="agenda-cfg-"))
        # Isola o cwd do `.env` real do repositório: o teste não pode depender
        # de o checkout ter ou não credenciais locais.
        self._cwd = Path.cwd()
        os.chdir(self.pasta)
        self.addCleanup(os.chdir, self._cwd)
        self.limpar = mock.patch.dict(os.environ, {}, clear=False)
        self.limpar.start()
        for chave in (
            "AGENDA_ENV",
            "AGENDA_HOST",
            "AGENDA_PORT",
            "AGENDA_DB_PATH",
            "AGENDA_LOGS_DIR",
            "AGENDA_TZ_PADRAO",
            "AGENDA_JANELA_MAX_DIAS",
            "AGENDA_ALLOW_DELETE",
            "AGENDA_LOG_LEVEL",
            "AGENDA_ENV_FILE",
            "APPLE_ID",
            "APPLE_APP_PASSWORD",
            "AGENDA_ALIAS_PESSOAL",
            "AGENDA_ALIAS_TRABALHO",
            "AGENDA_ALIAS_FACULDADE",
            "AGENDA_ALIAS_ESTUDOS",
            "AGENDA_ALIAS_LEMBRETES",
        ):
            os.environ.pop(chave, None)

    def tearDown(self) -> None:
        self.limpar.stop()

    def test_padroes_com_credencial_no_ambiente(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        cfg = load_settings()
        self.assertIsInstance(cfg, Settings)
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(cfg.port, 8787)
        self.assertEqual(cfg.fuso_padrao, "America/Sao_Paulo")
        self.assertFalse(cfg.allow_delete)

    def test_le_arquivo_com_comentario_e_aspas(self) -> None:
        arquivo = self.pasta / "teste.env"
        _escrever(
            arquivo,
            "# comentário\n"
            "APPLE_ID=arquivo@exemplo.com\n"
            'APPLE_APP_PASSWORD="senha com espaço"\n'
            "AGENDA_PORT=9099\n"
            "export AGENDA_LOG_LEVEL=DEBUG\n",
            encoding="utf-8",
        )
        cfg = load_settings(env_file=arquivo)
        self.assertEqual(cfg.apple_username, "arquivo@exemplo.com")
        self.assertEqual(cfg.apple_app_password, "senha com espaço")
        self.assertEqual(cfg.port, 9099)
        self.assertEqual(cfg.log_level, "DEBUG")

    def test_ambiente_do_processo_vence_o_arquivo(self) -> None:
        arquivo = self.pasta / "teste.env"
        _escrever(arquivo, "APPLE_ID=do-arquivo\nAPPLE_APP_PASSWORD=x\nAGENDA_PORT=9000\n", encoding="utf-8")
        os.environ["AGENDA_PORT"] = "9111"
        cfg = load_settings(env_file=arquivo)
        self.assertEqual(cfg.port, 9111)

    def test_arquivo_pedido_e_ausente_falha(self) -> None:
        with self.assertRaises(ConfigError):
            load_settings(env_file=self.pasta / "nao-existe.env")

    def test_sem_credencial_falha(self) -> None:
        with self.assertRaises(ConfigError):
            load_settings()

    def test_senha_vazia_falha(self) -> None:
        os.environ["APPLE_ID"] = "teste@exemplo.com"
        os.environ["APPLE_APP_PASSWORD"] = "   "
        with self.assertRaises(ConfigError):
            load_settings()

    def test_host_nao_loopback_falha(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        os.environ["AGENDA_HOST"] = "0.0.0.0"
        with self.assertRaises(ConfigError):
            load_settings()

    def test_porta_invalida_falha(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        os.environ["AGENDA_PORT"] = "abc"
        with self.assertRaises(ConfigError):
            load_settings()

    def test_fuso_invalido_falha(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        os.environ["AGENDA_TZ_PADRAO"] = "Marte/Olympus"
        with self.assertRaises(ConfigError):
            load_settings()

    def test_booleano_invalido_falha(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        os.environ["AGENDA_ALLOW_DELETE"] = "talvez"
        with self.assertRaises(ConfigError):
            load_settings()

    def test_booleano_aceita_variantes(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        for valor in ("1", "true", "sim", "yes", "on"):
            os.environ["AGENDA_ALLOW_DELETE"] = valor
            self.assertTrue(load_settings().allow_delete, valor)

    def test_aliases_padrao_e_override_por_ambiente(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        cfg = load_settings()
        self.assertEqual(cfg.aliases["lembretes"], "Lembretes")
        self.assertEqual(cfg.aliases["pessoal"], "Pessoal")

        os.environ["AGENDA_ALIAS_LEMBRETES"] = "Lembretes ⚠️"
        cfg = load_settings()
        self.assertEqual(cfg.aliases["lembretes"], "Lembretes ⚠️")

    def test_aliases_vazio_duplicado_ou_controle_falha(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        os.environ["AGENDA_ALIAS_LEMBRETES"] = "   "
        with self.assertRaises(ConfigError):
            load_settings()

        os.environ["AGENDA_ALIAS_LEMBRETES"] = "Pessoal"
        with self.assertRaises(ConfigError):
            load_settings()

        os.environ["AGENDA_ALIAS_LEMBRETES"] = "Lembretes\nruim"
        with self.assertRaises(ConfigError):
            load_settings()

    def test_repr_nao_mostra_a_senha(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        cfg = load_settings()
        self.assertNotIn("senha-falsa-de-teste", repr(cfg))
        self.assertNotIn("senha-falsa-de-teste", str(cfg))

    def test_env_file_inexistente_falha(self) -> None:
        os.environ.update(AMBIENTE_BASE)
        os.environ["AGENDA_ENV_FILE"] = str(self.pasta / "nao-existe.env")
        with self.assertRaises(ConfigError) as erro:
            load_settings()
        self.assertIn("AGENDA_ENV_FILE", str(erro.exception))

    def test_env_file_indicado_e_lido(self) -> None:
        arquivo = self.pasta / "real.env"
        _escrever(arquivo, "AGENDA_PORT=9911\nAGENDA_LOG_LEVEL=WARNING\n", encoding="utf-8")
        os.environ.update(AMBIENTE_BASE)
        os.environ["AGENDA_ENV_FILE"] = str(arquivo)
        cfg = load_settings()
        self.assertEqual(cfg.port, 9911)
        self.assertEqual(cfg.log_level, "WARNING")

    def test_linha_sem_igual_falha(self) -> None:
        arquivo = self.pasta / "quebrado.env"
        _escrever(arquivo, "APPLE_ID=x\nlinha sem igual\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_settings(env_file=arquivo)


if __name__ == "__main__":
    unittest.main()
