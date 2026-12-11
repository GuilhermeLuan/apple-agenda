"""Tokens de acesso por agente: geração, hash, escopo, emissão e revogação.

Regras de `docs/02-seguranca.md` §3 e assinaturas de `docs/06-interfaces.md` §7.

O token em claro existe apenas no retorno de `emitir()` (e na saída do CLI).
No banco fica somente o SHA-256 em bytes; a comparação usa `hmac.compare_digest`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

PREFIXO = "oaa_v1_"
AGENTE_MAX = 64
DIAS_PADRAO = 90
DIAS_MAX = 180

_PARTE_ALEATORIA = 43  # secrets.token_urlsafe(32) produz 43 caracteres
_ALFABETO = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
)
_FORMATO_TS = "%Y-%m-%dT%H:%M:%SZ"

ALIASES_EVENTOS = ("pessoal", "trabalho", "faculdade", "estudos")
ALIAS_LEMBRETES = "lembretes"
ALIASES = ALIASES_EVENTOS + (ALIAS_LEMBRETES,)
ACOES = ("read", "create", "update", "delete")

_ESCOPO_RE = re.compile(
    r"^(?P<recurso>events|reminders):(?P<alias>[a-z]+):"
    r"(?P<acao>read|create|update|delete)$"
)

# Presets de `02-seguranca.md` §3.2: escrita nunca inclui delete.
_PRESET_ACOES: dict[str, tuple[str, ...]] = {
    "leitura": ("read",),
    "escrita": ("read", "create", "update"),
    "exclusao": ("delete", "read"),
}


@dataclass(frozen=True)
class TokenInfo:
    """Identidade que o middleware entrega ao handler; nunca contém o token."""

    token_id: str
    agente: str
    escopos: tuple[str, ...]


@dataclass(frozen=True)
class TokenEmitido:
    token_id: str
    token: str = field(repr=False)  # em claro, exibido uma única vez
    agente: str
    escopos: tuple[str, ...]
    expira_em: str


def gerar() -> tuple[str, str]:
    """Devolve (token_em_claro, hash_sha256_hex). O claro só existe aqui."""
    claro = PREFIXO + secrets.token_urlsafe(32)
    if len(claro) != len(PREFIXO) + _PARTE_ALEATORIA:  # defensivo, não deve ocorrer
        raise RuntimeError("gerador de token produziu tamanho inesperado")
    return claro, hash_token(claro)


def hash_token(token: str) -> str:
    """SHA-256 do token em hexadecimal (64 caracteres)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def validar_formato(token: object) -> bool:
    """Aceita exatamente `oaa_v1_` + 43 caracteres url-safe (50 no total)."""
    if not isinstance(token, str):
        return False
    if len(token) != len(PREFIXO) + _PARTE_ALEATORIA:
        return False
    if not token.startswith(PREFIXO):
        return False
    return all(caractere in _ALFABETO for caractere in token[len(PREFIXO) :])


def _agora() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _formatar_ts(momento: datetime) -> str:
    return momento.astimezone(timezone.utc).strftime(_FORMATO_TS)


def _ler_ts(valor: object) -> datetime | None:
    if not isinstance(valor, str):
        return None
    try:
        return datetime.strptime(valor, _FORMATO_TS).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _snapshot_token(token_id: str, prefixo: str) -> str:
    """Snapshot mínimo de auditoria: id e prefixo, nunca token ou hash."""
    return json.dumps(
        {"token_id": token_id, "prefixo": prefixo},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _registrar_auditoria_admin(
    conn: sqlite3.Connection,
    *,
    acao: str,
    token_id: str,
    agente: str,
    prefixo: str,
    antes: bool = False,
) -> None:
    """Grava a ação administrativa na mesma transação de `emitir`/`revogar`.

    A CLI local não tem token de operador: `token_id` identifica o token
    afetado, que é o dado estável disponível. O snapshot leva só id e prefixo.
    """
    snapshot = _snapshot_token(token_id, prefixo)
    conn.execute(
        """
        INSERT INTO audit_log (
            ts, categoria, token_id, agente, acao, recurso_tipo, recurso_id,
            antes, depois, resultado
        ) VALUES (?, 'admin', ?, ?, ?, 'token', ?, ?, ?, 'success')
        """,
        (
            _formatar_ts(_agora()),
            token_id,
            agente,
            acao,
            token_id,
            snapshot if antes else None,
            None if antes else snapshot,
        ),
    )


def _trecho(valor: object, limite: int = 80) -> str:
    texto = repr(valor)
    return texto if len(texto) <= limite else texto[:limite] + "..."


def _validar_agente(agente: object) -> str:
    if not isinstance(agente, str):
        raise ValueError("agente deve ser texto.")
    nome = agente.strip()
    if not nome:
        raise ValueError("agente não pode ser vazio.")
    if len(nome) > AGENTE_MAX:
        raise ValueError(f"agente deve ter no máximo {AGENTE_MAX} caracteres.")
    if any(ord(caractere) < 32 or ord(caractere) == 127 for caractere in nome):
        raise ValueError("agente não pode conter caracteres de controle.")
    return nome


def _validar_dias(dias: object) -> int:
    if isinstance(dias, bool) or not isinstance(dias, int):
        raise ValueError("dias deve ser um inteiro.")
    if not 1 <= dias <= DIAS_MAX:
        raise ValueError(f"dias deve estar entre 1 e {DIAS_MAX}.")
    return dias


def _validar_escopo(escopo: object, operador: bool) -> str:
    if not isinstance(escopo, str):
        raise ValueError("escopo deve ser texto.")

    if escopo == "audit:read":
        if not operador:
            raise ValueError("escopo audit:read exige operador=True.")
        return escopo

    if "*" in escopo:
        raise ValueError(f"curinga não é permitido no escopo: {_trecho(escopo)}")

    casamento = _ESCOPO_RE.fullmatch(escopo)
    if casamento is None:
        raise ValueError(
            "escopo inválido; use <recurso>:<alias>:<ação>, "
            "por exemplo events:pessoal:read."
        )

    recurso = casamento.group("recurso")
    alias = casamento.group("alias")
    if alias not in ALIASES:
        raise ValueError(f"alias desconhecido no escopo: {_trecho(alias)}")
    if recurso == "reminders" and alias != ALIAS_LEMBRETES:
        raise ValueError("o recurso reminders só aceita o alias lembretes.")
    if recurso == "events" and alias == ALIAS_LEMBRETES:
        raise ValueError("o alias lembretes só aceita o recurso reminders.")
    return escopo


def _normalizar_escopos(
    escopos: Sequence[str], operador: bool
) -> tuple[str, ...]:
    if isinstance(escopos, (str, bytes)) or not isinstance(escopos, Sequence):
        raise ValueError("escopos deve ser uma sequência de escopos.")
    if not isinstance(operador, bool):
        raise ValueError("operador deve ser booleano.")

    normalizados: list[str] = []
    for bruto in escopos:
        escopo = _validar_escopo(bruto, operador)
        if escopo not in normalizados:
            normalizados.append(escopo)
    if not normalizados:
        raise ValueError(
            "informe ao menos um escopo; token sem escopo não faz nada."
        )
    return tuple(normalizados)


def preset(nome: str, aliases: Sequence[str]) -> tuple[str, ...]:
    """Monta escopos de um preset: leitura, escrita (sem delete) ou exclusao."""
    if nome not in _PRESET_ACOES:
        raise ValueError(
            "preset inválido; use leitura, escrita ou exclusao."
        )
    if isinstance(aliases, (str, bytes)) or not isinstance(aliases, Sequence):
        raise ValueError("aliases deve ser uma sequência de alias.")

    escolhidos: list[str] = []
    for alias in aliases:
        if not isinstance(alias, str) or alias not in ALIASES:
            raise ValueError(f"alias desconhecido: {_trecho(alias)}")
        if alias not in escolhidos:
            escolhidos.append(alias)
    if not escolhidos:
        raise ValueError("informe ao menos um alias para o preset.")

    escopos: list[str] = []
    for alias in escolhidos:
        recurso = "reminders" if alias == ALIAS_LEMBRETES else "events"
        for acao in _PRESET_ACOES[nome]:
            escopos.append(f"{recurso}:{alias}:{acao}")
    return tuple(escopos)


def preset_leitura(aliases: Sequence[str]) -> tuple[str, ...]:
    return preset("leitura", aliases)


def preset_escrita(aliases: Sequence[str]) -> tuple[str, ...]:
    """Leitura + criação + edição; nunca inclui delete."""
    return preset("escrita", aliases)


def preset_exclusao(aliases: Sequence[str]) -> tuple[str, ...]:
    """Delete + leitura, porque apagar exige ETag."""
    return preset("exclusao", aliases)


def emitir(
    conn: sqlite3.Connection,
    agente: str,
    escopos: Sequence[str],
    dias: int = DIAS_PADRAO,
    operador: bool = False,
) -> TokenEmitido:
    """Emite um token e grava hash, prefixo e auditoria. O claro volta uma vez.

    Token e audit_log entram na mesma transação: se a auditoria falhar, nada
    fica gravado. O CLI precisa do token persistido ao sair.
    """
    nome = _validar_agente(agente)
    lista = _normalizar_escopos(escopos, operador)
    validade = _validar_dias(dias)

    claro, _ = gerar()
    token_id = str(uuid.uuid4())
    criado = _agora()
    expira = criado + timedelta(days=validade)
    criado_txt = _formatar_ts(criado)
    expira_txt = _formatar_ts(expira)

    try:
        conn.execute(
            """
            INSERT INTO tokens (
                token_id, token_hash, prefixo, agente, escopos,
                criado_em, expira_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token_id,
                hashlib.sha256(claro.encode("utf-8")).digest(),
                claro[:12],
                nome,
                json.dumps(lista, ensure_ascii=False, separators=(",", ":")),
                criado_txt,
                expira_txt,
            ),
        )
        _registrar_auditoria_admin(
            conn,
            acao="token.emitir",
            token_id=token_id,
            agente=nome,
            prefixo=claro[:12],
        )
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise

    return TokenEmitido(
        token_id=token_id,
        token=claro,
        agente=nome,
        escopos=lista,
        expira_em=expira_txt,
    )


def verificar(conn: sqlite3.Connection, token: str) -> TokenInfo | None:
    """Devolve TokenInfo, ou None para malformado, desconhecido, revogado ou expirado.

    Não atualiza `ultimo_uso_em`: isso é responsabilidade do servidor, no máximo
    a cada 60 s, para não transformar leitura em escrita (05-dados.md §3).
    """
    if not validar_formato(token):
        return None

    digest = hashlib.sha256(token.encode("utf-8")).digest()
    linha = conn.execute(
        """
        SELECT token_id, token_hash, agente, escopos, expira_em, revogado_em
        FROM tokens
        WHERE token_hash = ? OR token_hash = ?
        """,
        (digest, digest.hex()),
    ).fetchone()
    if linha is None:
        return None

    token_id, armazenado, agente, escopos_json, expira_em, revogado_em = linha

    if isinstance(armazenado, str):
        try:
            armazenado = bytes.fromhex(armazenado)
        except ValueError:
            return None
    elif isinstance(armazenado, (bytearray, memoryview)):
        armazenado = bytes(armazenado)
    if not isinstance(armazenado, bytes):
        return None
    if not hmac.compare_digest(armazenado, digest):
        return None
    if revogado_em is not None:
        return None

    expira = _ler_ts(expira_em)
    if expira is None or expira <= _agora():
        return None

    try:
        escopos = json.loads(escopos_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(escopos, list) or not all(
        isinstance(escopo, str) for escopo in escopos
    ):
        return None
    try:
        for escopo in escopos:
            _validar_escopo(escopo, operador=True)
    except ValueError:
        return None

    return TokenInfo(
        token_id=str(token_id),
        agente=str(agente),
        escopos=tuple(escopos),
    )


def listar(conn: sqlite3.Connection) -> list[dict]:
    """Lista metadados dos tokens. Nunca devolve o hash nem o token em claro."""
    agora = _agora()
    linhas = conn.execute(
        """
        SELECT token_id, prefixo, agente, escopos, criado_em, expira_em,
               revogado_em, ultimo_uso_em
        FROM tokens
        ORDER BY criado_em DESC, token_id
        """
    ).fetchall()

    saida: list[dict] = []
    for (
        token_id,
        prefixo,
        agente,
        escopos_json,
        criado_em,
        expira_em,
        revogado_em,
        ultimo_uso_em,
    ) in linhas:
        try:
            escopos = json.loads(escopos_json)
        except (TypeError, ValueError):
            escopos = []
        if not isinstance(escopos, list):
            escopos = []
        expira = _ler_ts(expira_em)
        saida.append(
            {
                "token_id": str(token_id),
                "prefixo": str(prefixo),
                "agente": str(agente),
                "escopos": escopos,
                "criado_em": criado_em,
                "expira_em": expira_em,
                "revogado_em": revogado_em,
                "ultimo_uso_em": ultimo_uso_em,
                "ativo": revogado_em is None
                and expira is not None
                and expira > agora,
            }
        )
    return saida


def revogar(conn: sqlite3.Connection, token_id: str) -> bool:
    """Revoga agora e audita. Devolve True só se havia um token ativo.

    Revogação e auditoria entram na mesma transação; falhou a auditoria, o
    token continua ativo. Revogação é imediata: `verificar` lê o banco.
    """
    if not isinstance(token_id, str) or not token_id.strip():
        raise ValueError("token_id não pode ser vazio.")

    identificador = token_id.strip()
    linha = conn.execute(
        "SELECT agente, prefixo FROM tokens WHERE token_id = ?", (identificador,)
    ).fetchone()
    if linha is None:
        return False
    agente, prefixo = linha

    try:
        cursor = conn.execute(
            """
            UPDATE tokens
            SET revogado_em = ?
            WHERE token_id = ? AND revogado_em IS NULL
            """,
            (_formatar_ts(_agora()), identificador),
        )
        if cursor.rowcount != 1:
            if conn.in_transaction:
                conn.rollback()
            return False
        _registrar_auditoria_admin(
            conn,
            acao="token.revogar",
            token_id=identificador,
            agente=str(agente),
            prefixo=str(prefixo),
            antes=True,
        )
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return True
