"""Carregamento e validação da configuração (arquivo de ambiente + variáveis)."""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agenda.errors import ConfigError
from agenda.segredo import checar_permissao_arquivo

NIVEIS_LOG = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
AMBIENTES = {"dev", "prod"}
_VERDADEIROS = {"1", "true", "sim", "yes", "on"}
_FALSOS = {"0", "false", "nao", "não", "no", "off"}

# Aliases canônicos: são os nomes usados nos escopos dos tokens. A configuração
# (AGENDA_ALIAS_<ALIAS>) só decide qual calendário/lista do iCloud cada alias
# representa, pelo nome exibido. Os defaults mantêm o comportamento da v1.
ALIASES_EVENTOS = ("pessoal", "trabalho", "faculdade", "estudos")
ALIAS_LEMBRETES = "lembretes"
ALIASES = ALIASES_EVENTOS + (ALIAS_LEMBRETES,)
ALIASES_PADRAO = {
    "pessoal": "Pessoal",
    "trabalho": "Trabalho",
    "faculdade": "Faculdade",
    "estudos": "Estudos",
    "lembretes": "Lembretes",
}


@dataclass(frozen=True)
class Settings:
    env: str = "dev"
    host: str = "127.0.0.1"
    port: int = 8787
    db_path: Path = Path("data/agenda.db")
    logs_dir: Path = Path("logs")
    apple_username: str = ""
    apple_app_password: str = field(default="", repr=False)
    fuso_padrao: str = "America/Sao_Paulo"
    janela_max_dias: int = 90
    allow_delete: bool = False
    log_level: str = "INFO"
    aliases: dict[str, str] = field(
        default_factory=lambda: dict(ALIASES_PADRAO)
    )


def load_settings(env_file: Path | None = None) -> Settings:
    """Lê o arquivo de ambiente e o ambiente do processo, valida e devolve Settings.

    O ambiente do processo tem precedência sobre o arquivo. Variável ausente ou
    inválida em item obrigatório levanta ConfigError no boot.
    """
    arquivo = _resolver_arquivo(env_file)
    valores: dict[str, str] = {}
    if arquivo is not None:
        # Arquivo indicado de propósito é o arquivo de segredo de produção:
        # exige 600 e diretório 700. O `.env` implícito do desenvolvimento não
        # carrega a senha e serve só para porta e caminhos.
        explicito = env_file is not None or bool(os.environ.get("AGENDA_ENV_FILE"))
        if explicito:
            checar_permissao_arquivo(arquivo)
        valores.update(_ler_arquivo(arquivo))

    def obter(chave: str, padrao: str | None = None) -> str | None:
        valor = os.environ.get(chave, valores.get(chave, padrao))
        return valor.strip() if isinstance(valor, str) else valor

    env = (obter("AGENDA_ENV", "dev") or "dev").lower()
    if env not in AMBIENTES:
        raise ConfigError("AGENDA_ENV deve ser 'dev' ou 'prod'.")

    host = obter("AGENDA_HOST", "127.0.0.1") or "127.0.0.1"
    if host not in {"127.0.0.1", "localhost"}:
        raise ConfigError("AGENDA_HOST deve ser 127.0.0.1 ou localhost.")

    porta = _inteiro(obter("AGENDA_PORT", "8787"), "AGENDA_PORT", 1, 65535)

    db_path = Path(obter("AGENDA_DB_PATH", "data/agenda.db") or "data/agenda.db")
    logs_dir = Path(obter("AGENDA_LOGS_DIR", "logs") or "logs")

    usuario = obter("APPLE_ID") or ""
    if not usuario:
        raise ConfigError("APPLE_ID é obrigatório.")
    senha = obter("APPLE_APP_PASSWORD") or ""
    if not senha:
        raise ConfigError("APPLE_APP_PASSWORD é obrigatório.")

    fuso = obter("AGENDA_TZ_PADRAO", "America/Sao_Paulo") or "America/Sao_Paulo"
    try:
        ZoneInfo(fuso)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError("AGENDA_TZ_PADRAO deve ser um fuso IANA válido.") from exc

    janela = _inteiro(obter("AGENDA_JANELA_MAX_DIAS", "90"), "AGENDA_JANELA_MAX_DIAS", 1, 3660)

    allow_delete = _booleano(obter("AGENDA_ALLOW_DELETE", "false"), "AGENDA_ALLOW_DELETE")

    nivel = (obter("AGENDA_LOG_LEVEL", "INFO") or "INFO").upper()
    if nivel not in NIVEIS_LOG:
        raise ConfigError("AGENDA_LOG_LEVEL inválido; use DEBUG, INFO, WARNING, ERROR ou CRITICAL.")

    aliases = _carregar_aliases(obter)

    return Settings(
        env=env,
        host=host,
        port=porta,
        db_path=db_path,
        logs_dir=logs_dir,
        apple_username=usuario,
        apple_app_password=senha,
        fuso_padrao=fuso,
        janela_max_dias=janela,
        allow_delete=allow_delete,
        log_level=nivel,
        aliases=aliases,
    )


def _normalizar_nome(valor: str) -> str:
    texto = unicodedata.normalize("NFKD", valor)
    sem_acento = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(sem_acento.casefold().split())


def _carregar_aliases(obter) -> dict[str, str]:
    """Lê AGENDA_ALIAS_<ALIAS>=<nome exibido>; vazio/duplicado falha no boot."""
    aliases: dict[str, str] = {}
    vistos: dict[str, str] = {}
    for alias in ALIASES:
        chave = f"AGENDA_ALIAS_{alias.upper()}"
        valor = (obter(chave, ALIASES_PADRAO[alias]) or "").strip()
        if not valor:
            raise ConfigError(f"{chave} não pode ser vazio.")
        if len(valor) > 255:
            raise ConfigError(f"{chave} deve ter no máximo 255 caracteres.")
        if any(ord(c) < 32 or ord(c) == 127 for c in valor):
            raise ConfigError(f"{chave} contém caractere de controle.")
        normalizado = _normalizar_nome(valor)
        if normalizado in vistos:
            anterior = vistos[normalizado]
            raise ConfigError(
                f"{chave} aponta para o mesmo calendário que AGENDA_ALIAS_{anterior.upper()}."
            )
        vistos[normalizado] = alias
        aliases[alias] = valor
    return aliases


def _resolver_arquivo(env_file: Path | None) -> Path | None:
    """Arquivo de ambiente explícito, ou `.env` no diretório atual, ou nada.

    Arquivo pedido explicitamente e ausente é erro de operador: falha no boot,
    sem cair para valor padrão silencioso.
    """
    if env_file is not None:
        caminho = Path(env_file)
        if not caminho.is_file():
            raise ConfigError(f"Arquivo de ambiente não encontrado: {caminho}")
        return caminho
    indicado = os.environ.get("AGENDA_ENV_FILE")
    if indicado:
        caminho = Path(indicado)
        if not caminho.is_file():
            raise ConfigError(f"AGENDA_ENV_FILE aponta para arquivo inexistente: {caminho}")
        return caminho
    padrao = Path(".env")
    return padrao if padrao.is_file() else None


def _ler_arquivo(arquivo: Path) -> dict[str, str]:
    """Lê `CHAVE=valor` por linha, com comentário `#` e aspas opcionais."""
    try:
        texto = arquivo.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Não foi possível ler o arquivo de ambiente: {arquivo}") from exc

    valores: dict[str, str] = {}
    for numero, bruta in enumerate(texto.splitlines(), start=1):
        linha = bruta.strip()
        if not linha or linha.startswith("#"):
            continue
        if linha.startswith("export "):
            linha = linha[len("export ") :].strip()
        if "=" not in linha:
            raise ConfigError(f"Linha {numero} do arquivo de ambiente não tem '='.")
        chave, _, valor = linha.partition("=")
        chave = chave.strip()
        valor = valor.strip()
        if not chave:
            raise ConfigError(f"Linha {numero} do arquivo de ambiente não tem chave.")
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
            valor = valor[1:-1]
        valores[chave] = valor
    return valores


def _inteiro(valor: str | None, nome: str, minimo: int, maximo: int) -> int:
    try:
        numero = int(str(valor).strip()) if valor is not None else minimo
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{nome} deve ser um número inteiro.") from exc
    if not minimo <= numero <= maximo:
        raise ConfigError(f"{nome} deve estar entre {minimo} e {maximo}.")
    return numero


def _booleano(valor: str | None, nome: str) -> bool:
    texto = (valor or "").strip().lower()
    if texto in _VERDADEIROS:
        return True
    if texto in _FALSOS:
        return False
    raise ConfigError(f"{nome} deve ser true ou false.")
