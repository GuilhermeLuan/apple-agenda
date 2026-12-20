"""Testes de tokens (INI-5): formato, hash, escopo, emissão, revogação e CLI."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone

import pytest

from agenda.cli.tokens import main as cli_main
from agenda.storage import db as storage_db
from agenda.tokens import (
    AGENTE_MAX,
    PREFIXO,
    emitir,
    gerar,
    hash_token,
    listar,
    preset,
    preset_escrita,
    preset_exclusao,
    preset_leitura,
    revogar,
    validar_formato,
    verificar,
)

TOKEN_RE = re.compile(r"oaa_v1_[A-Za-z0-9_-]{43}")

DDL_TOKENS = """
CREATE TABLE tokens (
    token_id      TEXT PRIMARY KEY,
    token_hash    BLOB NOT NULL UNIQUE,
    prefixo       TEXT NOT NULL,
    agente        TEXT NOT NULL,
    escopos       TEXT NOT NULL,
    criado_em     TEXT NOT NULL,
    expira_em     TEXT NOT NULL,
    revogado_em   TEXT,
    ultimo_uso_em TEXT
) STRICT;
"""


def _novo_banco(caminho) -> sqlite3.Connection:
    """Banco com a migração real: tokens + audit_log + gatilhos."""
    conn = storage_db.connect(caminho)
    storage_db.init_db(conn)
    return conn


@pytest.fixture
def conn(tmp_path):
    conexao = _novo_banco(tmp_path / "agenda.db")
    yield conexao
    conexao.close()


def _valores_da_tabela(conn: sqlite3.Connection):
    for linha in conn.execute("SELECT * FROM tokens"):
        yield from tuple(linha)


def _auditoria(conn: sqlite3.Connection, acao: str):
    return conn.execute(
        """
        SELECT ts, categoria, token_id, agente, acao, recurso_tipo, recurso_id,
               antes, depois, resultado
        FROM audit_log
        WHERE acao = ?
        ORDER BY audit_id
        """,
        (acao,),
    ).fetchall()


def _inserir_token_minimo(conn: sqlite3.Connection, token_id: str = "id-x") -> None:
    token, digest = gerar()
    conn.execute(
        """
        INSERT INTO tokens (token_id, token_hash, prefixo, agente, escopos,
                            criado_em, expira_em)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            token_id,
            bytes.fromhex(digest),
            token[:12],
            "x",
            '["events:pessoal:read"]',
            "2026-01-01T00:00:00Z",
            "2999-01-01T00:00:00Z",
        ),
    )
    conn.commit()


# --- formato e hash ---------------------------------------------------------


def test_gerar_tem_prefixo_tamanho_e_entropia():
    token_a, hash_a = gerar()
    token_b, _ = gerar()

    assert len(token_a) == 50
    assert token_a.startswith(PREFIXO)
    assert validar_formato(token_a)
    assert token_a != token_b
    assert len(hash_a) == 64
    assert hash_token(token_a) == hash_a
    assert bytes.fromhex(hash_a)


@pytest.mark.parametrize(
    "token",
    [
        "",
        PREFIXO + "a" * 42,
        PREFIXO + "a" * 44,
        "oaa_v2_" + "a" * 43,
        PREFIXO + "a" * 42 + "!",
        PREFIXO + "a" * 42 + " ",
        PREFIXO + "a" * 42 + "\n",
        "oaa_v1_",
        "*",
        None,
        123,
        b"oaa_v1_" + b"a" * 43,
    ],
)
def test_validar_formato_rejeita(token):
    assert validar_formato(token) is False


def test_validar_formato_aceita_alfabeto_url_safe():
    assert validar_formato(PREFIXO + "a" * 41 + "-_")
    assert validar_formato(PREFIXO + "A" * 43)


def test_hash_nao_reverte_e_e_deterministico():
    token, _ = gerar()
    digest = hash_token(token)

    assert digest != token
    assert token not in digest
    assert len(bytes.fromhex(digest)) == 32
    assert hash_token(token) == digest


# --- emissão ----------------------------------------------------------------


def test_emitir_grava_hash_e_devolve_claro_uma_vez(conn):
    emitido = emitir(conn, "front", ["events:pessoal:read"])

    assert validar_formato(emitido.token)
    assert emitido.escopos == ("events:pessoal:read",)
    assert emitido.agente == "front"

    linha = conn.execute(
        "SELECT token_hash, prefixo, agente, escopos FROM tokens WHERE token_id = ?",
        (emitido.token_id,),
    ).fetchone()
    assert linha is not None
    assert isinstance(linha[0], bytes)
    assert linha[0] == bytes.fromhex(hash_token(emitido.token))
    assert linha[1] == emitido.token[:12]
    assert linha[2] == "front"
    assert json.loads(linha[3]) == ["events:pessoal:read"]

    info = verificar(conn, emitido.token)
    assert info is not None
    assert info.token_id == emitido.token_id
    assert info.agente == "front"
    assert info.escopos == ("events:pessoal:read",)


def test_emitir_registra_auditoria_admin_sem_segredo(conn):
    emitido = emitir(conn, "front", ["events:pessoal:read"])

    linhas = _auditoria(conn, "token.emitir")
    assert len(linhas) == 1
    linha = linhas[0]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", linha["ts"])
    assert linha["categoria"] == "admin"
    assert linha["token_id"] == emitido.token_id
    assert linha["agente"] == "front"
    assert linha["recurso_tipo"] == "token"
    assert linha["recurso_id"] == emitido.token_id
    assert linha["antes"] is None
    assert json.loads(linha["depois"]) == {
        "token_id": emitido.token_id,
        "prefixo": emitido.token[:12],
    }
    assert linha["resultado"] == "success"

    texto = json.dumps(
        {chave: linha[chave] for chave in linha.keys()}, ensure_ascii=False
    )
    assert emitido.token not in texto
    assert hash_token(emitido.token) not in texto


def test_repr_de_tokenemitido_nao_vaza_claro(conn):
    emitido = emitir(conn, "qa", ["events:trabalho:read"])
    assert emitido.token not in repr(emitido)


def test_token_em_claro_nao_aparece_em_nenhuma_coluna(conn):
    emitido = emitir(conn, "qa", ["events:trabalho:read"])

    for valor in _valores_da_tabela(conn):
        if isinstance(valor, (bytes, bytearray)):
            assert emitido.token.encode() not in bytes(valor)
        elif valor is not None:
            assert emitido.token not in str(valor)


def test_emitir_deduplica_escopos_preservando_ordem(conn):
    emitido = emitir(
        conn,
        "back",
        [
            "events:trabalho:update",
            "events:trabalho:read",
            "events:trabalho:update",
        ],
    )
    assert emitido.escopos == (
        "events:trabalho:update",
        "events:trabalho:read",
    )


def test_audit_read_exige_operador(conn):
    with pytest.raises(ValueError, match="operador"):
        emitir(conn, "curioso", ["audit:read"])
    assert conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 0

    emitido = emitir(conn, "operador", ["audit:read"], operador=True)
    info = verificar(conn, emitido.token)
    assert info is not None
    assert info.escopos == ("audit:read",)


@pytest.mark.parametrize(
    "escopo",
    [
        "",
        "*",
        "events:*:read",
        "events:pessoal",
        "events:pessoal:admin",
        "events:pessoal:read:extra",
        "calendars:pessoal:read",
        "events:Pessoal:read",
        "events:pessoal:READ",
        "reminders:pessoal:read",
        "events:lembretes:read",
        "audit:write",
    ],
)
def test_emitir_recusa_escopo_invalido(conn, escopo):
    with pytest.raises(ValueError):
        emitir(conn, "x", [escopo])
    assert conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 0


def test_emitir_recusa_lista_vazia_ou_tipo_errado(conn):
    with pytest.raises(ValueError, match="ao menos um escopo"):
        emitir(conn, "x", [])
    with pytest.raises(ValueError, match="sequência"):
        emitir(conn, "x", "events:pessoal:read")
    with pytest.raises(ValueError, match="sequência"):
        emitir(conn, "x", None)


@pytest.mark.parametrize("dias", [0, -1, 181, 1000, True, "90", 1.5])
def test_emitir_recusa_validade_invalida(conn, dias):
    with pytest.raises(ValueError):
        emitir(conn, "x", ["events:pessoal:read"], dias=dias)


def test_emitir_aceita_180_dias(conn):
    emitido = emitir(conn, "x", ["events:pessoal:read"], dias=180)
    expira = datetime.strptime(emitido.expira_em, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    assert expira > datetime.now(timezone.utc)


@pytest.mark.parametrize(
    "agente",
    ["", "   ", "a" * (AGENTE_MAX + 1), "a\nb", "a\x00b", None, 123],
)
def test_emitir_recusa_agente_invalido(conn, agente):
    with pytest.raises(ValueError):
        emitir(conn, agente, ["events:pessoal:read"])


def test_emitir_aceita_agente_no_limite(conn):
    emitido = emitir(conn, "a" * AGENTE_MAX, ["events:pessoal:read"])
    assert emitido.agente == "a" * AGENTE_MAX


# --- verificação ------------------------------------------------------------


def test_verificar_recusa_token_desconhecido_ou_malformado(conn):
    desconhecido, _ = gerar()
    assert verificar(conn, desconhecido) is None
    assert verificar(conn, "lixo") is None
    assert verificar(conn, None) is None


def test_verificar_recusa_revogado(conn):
    emitido = emitir(conn, "x", ["events:pessoal:read"])
    assert verificar(conn, emitido.token) is not None
    assert revogar(conn, emitido.token_id) is True
    assert verificar(conn, emitido.token) is None


def test_verificar_recusa_expirado(conn):
    emitido = emitir(conn, "x", ["events:pessoal:read"])
    conn.execute(
        "UPDATE tokens SET expira_em = ? WHERE token_id = ?",
        ("2000-01-01T00:00:00Z", emitido.token_id),
    )
    conn.commit()
    assert verificar(conn, emitido.token) is None


def test_verificar_recusa_expiracao_corrompida(conn):
    emitido = emitir(conn, "x", ["events:pessoal:read"])
    conn.execute(
        "UPDATE tokens SET expira_em = ? WHERE token_id = ?",
        ("lixo", emitido.token_id),
    )
    conn.commit()
    assert verificar(conn, emitido.token) is None


def test_verificar_recusa_escopo_corrompido(conn):
    emitido = emitir(conn, "x", ["events:pessoal:read"])
    conn.execute(
        "UPDATE tokens SET escopos = ? WHERE token_id = ?",
        ('["*"]', emitido.token_id),
    )
    conn.commit()
    assert verificar(conn, emitido.token) is None


# --- listagem e revogação ---------------------------------------------------


def test_revogar_e_idempotente_e_nao_inventa_token(conn):
    emitido = emitir(conn, "x", ["events:pessoal:read"])
    assert revogar(conn, emitido.token_id) is True
    assert revogar(conn, emitido.token_id) is False
    assert revogar(conn, "00000000-0000-0000-0000-000000000000") is False


def test_revogar_registra_auditoria_antes_sem_segredo(conn):
    emitido = emitir(conn, "back", ["events:trabalho:read"])
    assert revogar(conn, emitido.token_id) is True

    linhas = _auditoria(conn, "token.revogar")
    assert len(linhas) == 1
    linha = linhas[0]
    assert linha["categoria"] == "admin"
    assert linha["token_id"] == emitido.token_id
    assert linha["agente"] == "back"
    assert linha["recurso_tipo"] == "token"
    assert linha["recurso_id"] == emitido.token_id
    assert linha["depois"] is None
    assert json.loads(linha["antes"]) == {
        "token_id": emitido.token_id,
        "prefixo": emitido.token[:12],
    }
    assert linha["resultado"] == "success"

    texto = json.dumps(
        {chave: linha[chave] for chave in linha.keys()}, ensure_ascii=False
    )
    assert emitido.token not in texto
    assert hash_token(emitido.token) not in texto


def test_revogar_ja_revogado_nao_duplica_auditoria(conn):
    emitido = emitir(conn, "x", ["events:pessoal:read"])
    assert revogar(conn, emitido.token_id) is True
    assert revogar(conn, emitido.token_id) is False
    assert len(_auditoria(conn, "token.revogar")) == 1


def test_emitir_sem_audit_log_falha_fechado(tmp_path):
    conn = sqlite3.connect(tmp_path / "sem-audit.db")
    conn.executescript(DDL_TOKENS)
    with pytest.raises(sqlite3.Error):
        emitir(conn, "x", ["events:pessoal:read"])
    assert conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 0
    conn.close()


def test_revogar_sem_audit_log_falha_fechado(tmp_path):
    conn = sqlite3.connect(tmp_path / "sem-audit.db")
    conn.executescript(DDL_TOKENS)
    _inserir_token_minimo(conn)
    with pytest.raises(sqlite3.Error):
        revogar(conn, "id-x")
    linha = conn.execute(
        "SELECT revogado_em FROM tokens WHERE token_id = 'id-x'"
    ).fetchone()
    assert linha[0] is None
    conn.close()


def test_listar_nao_expoe_hash_nem_claro(conn):
    primeiro = emitir(conn, "front", ["events:pessoal:read"])
    segundo = emitir(conn, "back", ["events:trabalho:read"])
    revogar(conn, segundo.token_id)

    itens = listar(conn)
    assert len(itens) == 2
    por_id = {item["token_id"]: item for item in itens}
    assert por_id[primeiro.token_id]["ativo"] is True
    assert por_id[segundo.token_id]["ativo"] is False
    for item in itens:
        assert "token_hash" not in item
        assert primeiro.token not in json.dumps(item, ensure_ascii=False)
        assert segundo.token not in json.dumps(item, ensure_ascii=False)


# --- presets ----------------------------------------------------------------


def test_presets_respeitam_escrita_sem_delete():
    assert preset_leitura(["pessoal"]) == ("events:pessoal:read",)
    assert preset_escrita(["pessoal"]) == (
        "events:pessoal:read",
        "events:pessoal:create",
        "events:pessoal:update",
    )
    assert preset_exclusao(["pessoal"]) == (
        "events:pessoal:delete",
        "events:pessoal:read",
    )
    assert preset_leitura(["lembretes"]) == ("reminders:lembretes:read",)


def test_preset_exclusao_emite_delete_e_read(conn):
    escopos = preset_exclusao(["pessoal"])
    assert set(escopos) == {"events:pessoal:delete", "events:pessoal:read"}

    emitido = emitir(conn, "x", escopos)
    assert "events:pessoal:delete" in emitido.escopos
    assert "events:pessoal:read" in emitido.escopos


def test_escopo_cru_delete_sem_read_e_aceito(conn):
    emitido = emitir(conn, "x", ["events:pessoal:delete"])
    assert emitido.escopos == ("events:pessoal:delete",)


def test_preset_recusa_nome_ou_alias_invalido():
    with pytest.raises(ValueError, match="preset"):
        preset("tudo", ["pessoal"])
    with pytest.raises(ValueError, match="alias"):
        preset("leitura", ["*"])
    with pytest.raises(ValueError, match="ao menos um alias"):
        preset("leitura", [])


# --- CLI --------------------------------------------------------------------


def test_cli_emitir_listar_revogar(tmp_path, capsys):
    caminho = tmp_path / "cli.db"
    _novo_banco(caminho).close()

    codigo = cli_main(
        [
            "emitir",
            "--db",
            str(caminho),
            "--agente",
            "front",
            "--escopo",
            "events:pessoal:read",
        ]
    )
    saida = capsys.readouterr().out
    assert codigo == 0
    casamento = TOKEN_RE.search(saida)
    assert casamento is not None
    token = casamento.group(0)
    assert saida.count(token) == 1

    conn = storage_db.connect(caminho)
    info = verificar(conn, token)
    assert info is not None
    assert info.agente == "front"
    emissao = _auditoria(conn, "token.emitir")
    assert len(emissao) == 1
    assert emissao[0]["token_id"] == info.token_id
    assert emissao[0]["agente"] == "front"
    assert emissao[0]["resultado"] == "success"
    assert token not in json.dumps(
        {chave: emissao[0][chave] for chave in emissao[0].keys()},
        ensure_ascii=False,
    )
    conn.close()

    codigo = cli_main(["listar", "--db", str(caminho)])
    listagem = capsys.readouterr().out
    assert codigo == 0
    assert token not in listagem
    assert "front" in listagem

    assert info is not None
    codigo = cli_main(
        ["revogar", "--db", str(caminho), "--token-id", info.token_id]
    )
    assert codigo == 0

    conn = storage_db.connect(caminho)
    assert verificar(conn, token) is None
    revogacao = _auditoria(conn, "token.revogar")
    assert len(revogacao) == 1
    assert revogacao[0]["token_id"] == info.token_id
    assert revogacao[0]["agente"] == "front"
    assert revogacao[0]["resultado"] == "success"
    assert token not in json.dumps(
        {chave: revogacao[0][chave] for chave in revogacao[0].keys()},
        ensure_ascii=False,
    )
    conn.close()


def test_cli_recusa_audit_read_sem_operador(tmp_path, capsys):
    caminho = tmp_path / "cli.db"
    _novo_banco(caminho).close()

    codigo = cli_main(
        [
            "emitir",
            "--db",
            str(caminho),
            "--agente",
            "x",
            "--escopo",
            "audit:read",
        ]
    )
    erro = capsys.readouterr().err
    assert codigo == 2
    assert "operador" in erro
    assert not TOKEN_RE.search(erro)


def test_cli_preset_expande_escopos_e_todos(tmp_path, capsys):
    caminho = tmp_path / "cli.db"
    _novo_banco(caminho).close()

    codigo = cli_main(
        [
            "emitir",
            "--db",
            str(caminho),
            "--agente",
            "openbot",
            "--preset",
            "escrita",
            "--alias",
            "pessoal",
            "--alias",
            "lembretes",
        ]
    )
    saida = capsys.readouterr().out
    assert codigo == 0
    token = TOKEN_RE.search(saida).group(0)
    conn = storage_db.connect(caminho)
    info = verificar(conn, token)
    assert info is not None
    assert info.escopos == (
        "events:pessoal:read",
        "events:pessoal:create",
        "events:pessoal:update",
        "reminders:lembretes:read",
        "reminders:lembretes:create",
        "reminders:lembretes:update",
    )
    conn.close()

    codigo = cli_main(
        [
            "emitir",
            "--db",
            str(caminho),
            "--agente",
            "total",
            "--preset",
            "escrita",
            "--todos",
            "--preset",
            "exclusao",
            "--alias",
            "pessoal",
        ]
    )
    saida = capsys.readouterr().out
    assert codigo == 0
    token = TOKEN_RE.search(saida).group(0)
    conn = storage_db.connect(caminho)
    info = verificar(conn, token)
    assert info is not None
    assert "events:trabalho:create" in info.escopos
    assert "reminders:lembretes:update" in info.escopos
    assert "events:pessoal:delete" in info.escopos
    assert "events:pessoal:read" in info.escopos
    conn.close()


@pytest.mark.parametrize(
    "argumentos",
    [
        ["--preset", "escrita"],
        ["--preset", "escrita", "--alias", "inexistente"],
        ["--alias", "pessoal"],
        ["--todos"],
        [],
    ],
)
def test_cli_preset_recusa_combinacao_invalida(tmp_path, capsys, argumentos):
    caminho = tmp_path / "cli.db"
    _novo_banco(caminho).close()
    assert cli_main(["emitir", "--db", str(caminho), "--agente", "x", *argumentos]) == 2
    erro = capsys.readouterr().err
    assert erro
    assert not TOKEN_RE.search(erro)


def test_cli_avisa_quando_banco_nao_existe(tmp_path, capsys):
    codigo = cli_main(["listar", "--db", str(tmp_path / "nao-existe.db")])
    assert codigo == 1
    assert "não encontrado" in capsys.readouterr().err


# --- atomicidade com a conexão real do serviço ---------------------------
# `db.connect` usa isolation_level=None: cada comando commita sozinho. Sem
# transação explícita, o token fica gravado mesmo quando a auditoria falha.
# Estes testes usam `db.connect` de propósito; `sqlite3.connect` esconderia o
# defeito porque abre transação implícita.


def _banco_sem_auditoria(tmp_path):
    conn = storage_db.connect(tmp_path / "sem-audit.db")
    conn.execute(
        """
        CREATE TABLE tokens (
            token_id      TEXT PRIMARY KEY,
            token_hash    BLOB NOT NULL UNIQUE,
            prefixo       TEXT NOT NULL,
            agente        TEXT NOT NULL,
            escopos       TEXT NOT NULL,
            criado_em     TEXT NOT NULL,
            expira_em     TEXT NOT NULL,
            revogado_em   TEXT,
            ultimo_uso_em TEXT
        ) STRICT
        """
    )
    return conn


def test_emitir_falha_fechada_sem_audit_log(tmp_path):
    conn = _banco_sem_auditoria(tmp_path)
    with pytest.raises(sqlite3.OperationalError):
        emitir(conn, "front", ("events:pessoal:read",))
    assert conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 0


def test_revogar_falha_fechada_sem_audit_log(tmp_path):
    conn = _banco_sem_auditoria(tmp_path)
    token_id = "978c2851-5bd9-48f0-b91f-a9e25531d118"
    conn.execute(
        """
        INSERT INTO tokens (token_id, token_hash, prefixo, agente, escopos,
                            criado_em, expira_em)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            token_id,
            b"\x00" * 32,
            "oaa_v1_abcde",
            "front",
            '["events:pessoal:read"]',
            "2026-01-01T00:00:00Z",
            "2026-12-01T00:00:00Z",
        ),
    )
    with pytest.raises(sqlite3.OperationalError):
        revogar(conn, token_id)
    linha = conn.execute(
        "SELECT revogado_em FROM tokens WHERE token_id = ?", (token_id,)
    ).fetchone()
    assert linha[0] is None


def test_emitir_com_banco_real_grava_token_e_auditoria(tmp_path):
    conn = storage_db.connect(tmp_path / "ok.db")
    storage_db.init_db(conn)
    emitido = emitir(conn, "front", ("events:pessoal:read",))
    assert conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 1
    acoes = [
        r[0] for r in conn.execute("SELECT acao FROM audit_log ORDER BY audit_id")
    ]
    assert acoes == ["token.emitir"]
    assert revogar(conn, emitido.token_id) is True
    acoes = [
        r[0] for r in conn.execute("SELECT acao FROM audit_log ORDER BY audit_id")
    ]
    assert acoes == ["token.emitir", "token.revogar"]
