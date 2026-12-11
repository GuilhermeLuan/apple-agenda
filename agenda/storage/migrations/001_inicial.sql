-- Migração 001 - esquema inicial da API de agenda da Apple.
-- Fonte: docs/05-dados.md §3. Nenhuma coluna foi inventada aqui.
-- Os PRAGMA de conexão (WAL, foreign_keys, busy_timeout, synchronous,
-- trusted_schema) são aplicados por agenda.storage.db.connect(), não por este
-- arquivo: journal_mode não pode mudar dentro de transação.

-- +migrate up

CREATE TABLE schema_version (
    versao      INTEGER PRIMARY KEY,
    aplicado_em TEXT NOT NULL
) STRICT;

-- 1) descoberta do shard (5.1 da arquitetura): uma linha só
CREATE TABLE shard_cache (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    host          TEXT NOT NULL,
    descoberto_em TEXT NOT NULL
) STRICT;

-- 2) metadados de calendário e lista de lembretes
-- alias NAO fica aqui: vem da configuracao fechada, que mapeia alias -> href;
-- calendar_id e hash do href (5.7), entao o codigo resolve alias -> calendar_id.
CREATE TABLE calendars (
    calendar_id      TEXT PRIMARY KEY,          -- cal_ + 12 hex (5.7)
    href             TEXT NOT NULL UNIQUE,
    nome             TEXT NOT NULL,
    tipo             TEXT NOT NULL CHECK (tipo IN ('calendar', 'reminders')),
    cor              TEXT,
    somente_leitura  INTEGER NOT NULL DEFAULT 0 CHECK (somente_leitura IN (0, 1)),
    sincronizado_em  TEXT NOT NULL
) STRICT;

-- 3) cache cru dos recursos .ics
CREATE TABLE resources (
    resource_id     TEXT PRIMARY KEY,           -- evt_/rem_ + hash do href (5.7)
    calendar_id     TEXT NOT NULL REFERENCES calendars(calendar_id) ON DELETE CASCADE,
    href            TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('VEVENT', 'VTODO')),
    uid             TEXT,
    etag            TEXT,
    raw_ics         BLOB NOT NULL,              -- bytes exatos da Apple, sem reescrita
    eh_recorrente   INTEGER NOT NULL DEFAULT 0 CHECK (eh_recorrente IN (0, 1)),
    sincronizado_em TEXT NOT NULL,
    UNIQUE (calendar_id, href)
) STRICT;

-- 4) tokens por agente (seção 3.1 da segurança)
CREATE TABLE tokens (
    token_id     TEXT PRIMARY KEY,              -- UUID
    token_hash   BLOB NOT NULL UNIQUE,          -- SHA-256, 32 bytes
    prefixo      TEXT NOT NULL,                 -- 12 primeiros caracteres, só para exibir
    agente       TEXT NOT NULL,
    escopos      TEXT NOT NULL,                 -- JSON array: ["events:pessoal:read"]
    criado_em    TEXT NOT NULL,
    expira_em    TEXT NOT NULL,
    revogado_em  TEXT,
    ultimo_uso_em TEXT
) STRICT;

-- 5) idempotência de escrita (5.6)
CREATE TABLE idempotency (
    chave         TEXT NOT NULL,
    token_id      TEXT NOT NULL,
    rota          TEXT NOT NULL,
    body_hash     TEXT NOT NULL,                -- SHA-256 do corpo canônico
    status        INTEGER,                      -- NULL enquanto em voo
    resposta_json TEXT,
    criado_em     TEXT NOT NULL,
    expira_em     TEXT NOT NULL,
    PRIMARY KEY (chave, token_id)
) STRICT;

-- 6) auditoria (seção 6.1 da segurança)
CREATE TABLE audit_log (
    audit_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL CHECK (ts GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    categoria       TEXT NOT NULL CHECK (categoria IN ('escrita', 'leitura', 'autenticacao', 'admin')),
    request_id      TEXT,
    token_id        TEXT,
    agente          TEXT,
    acao            TEXT NOT NULL,              -- event.create, reminder.complete, ...
    recurso_tipo    TEXT,
    recurso_id      TEXT,
    calendar_id     TEXT,
    alias           TEXT,
    uid             TEXT,
    antes           TEXT,                       -- JSON do snapshot, até 64 KiB
    depois          TEXT,
    resultado       TEXT NOT NULL CHECK (resultado IN ('pending', 'success', 'failed', 'unknown')),
    http_status     INTEGER,
    apple_status    INTEGER,
    etag            TEXT,
    idempotency_key TEXT,
    erro_codigo     TEXT,
    duracao_ms      INTEGER,
    prev_hash       TEXT                        -- reservado para v1.1; NULL na v1
) STRICT;

-- 7) contexto do purge, única forma de apagar auditoria
CREATE TABLE purge_ctx (
    id INTEGER PRIMARY KEY CHECK (id = 1)
) STRICT;

-- índices da migração 001 (justificativa e custo em 05-dados.md §4)
CREATE INDEX idx_resources_uid      ON resources (calendar_id, uid);
CREATE INDEX idx_audit_ts           ON audit_log (ts);
CREATE INDEX idx_audit_categoria_ts ON audit_log (categoria, ts);
CREATE INDEX idx_idem_expira        ON idempotency (expira_em);

-- auditoria não se edita. A única transição permitida é `pending` -> desfecho
-- (`success`, `failed` ou `unknown`): é o que o fluxo real faz depois da Apple
-- (03 §6) e o que o boot faz quando o processo caiu no meio.
-- Identidade e conteúdo original ficam congelados: cada coluna é conferida com
-- IS (comparação segura para NULL) e qualquer diferença trava o UPDATE.
-- Só `resultado` e as colunas de desfecho (`depois`, `http_status`,
-- `apple_status`, `etag`, `erro_codigo`, `duracao_ms`) podem ser gravadas junto,
-- porque o fechamento acontece num único UPDATE (02 §6.1).
-- Proibido: `success` -> `failed`, `failed` -> `success`, e qualquer UPDATE em
-- linha já fechada (OLD.resultado precisa ser 'pending').
CREATE TRIGGER audit_sem_update
BEFORE UPDATE ON audit_log
WHEN NOT (
        OLD.resultado = 'pending'
    AND NEW.resultado IN ('success', 'failed', 'unknown')
    AND NEW.audit_id        IS OLD.audit_id
    AND NEW.ts              IS OLD.ts
    AND NEW.categoria       IS OLD.categoria
    AND NEW.request_id      IS OLD.request_id
    AND NEW.token_id        IS OLD.token_id
    AND NEW.agente          IS OLD.agente
    AND NEW.acao            IS OLD.acao
    AND NEW.recurso_tipo    IS OLD.recurso_tipo
    AND NEW.recurso_id      IS OLD.recurso_id
    AND NEW.calendar_id     IS OLD.calendar_id
    AND NEW.alias           IS OLD.alias
    AND NEW.uid             IS OLD.uid
    AND NEW.antes           IS OLD.antes
    AND NEW.idempotency_key IS OLD.idempotency_key
    AND NEW.prev_hash       IS OLD.prev_hash
)
BEGIN
    SELECT RAISE(ABORT, 'audit_log e somente inclusao; so pending -> success/failed/unknown');
END;

-- exclusão de auditoria só dentro do purge, que marca a transação
CREATE TRIGGER audit_delete_so_no_purge
BEFORE DELETE ON audit_log
WHEN NOT EXISTS (SELECT 1 FROM purge_ctx WHERE id = 1)
BEGIN
    SELECT RAISE(ABORT, 'DELETE em audit_log fora do purge');
END;

-- shard_cache aceita uma linha só. No SQLite 3.45.1 o gatilho BEFORE INSERT
-- dispara ANTES da resolução do ON CONFLICT, então `WHEN EXISTS (...)` sem mais
-- nada abortaria também o UPSERT de renovação do host. A condição
-- `NEW.id <> 1` mantém o UPSERT funcionando e ainda barra uma segunda linha;
-- repetir o id 1 com INSERT comum esbarra no UNIQUE da chave primária.
CREATE TRIGGER shard_uma_linha
BEFORE INSERT ON shard_cache
WHEN EXISTS (SELECT 1 FROM shard_cache) AND NEW.id <> 1
BEGIN
    SELECT RAISE(ABORT, 'shard_cache aceita uma linha; use UPSERT');
END;

-- +migrate down

-- Volta atrás da 001. Só é aceita em banco sem auditoria: db.rollback_to()
-- recusa quando audit_log tem registros (05-dados.md §6).
DROP TABLE IF EXISTS purge_ctx;
DROP TABLE IF EXISTS audit_log;
DROP TABLE IF EXISTS idempotency;
DROP TABLE IF EXISTS tokens;
DROP TABLE IF EXISTS resources;
DROP TABLE IF EXISTS calendars;
DROP TABLE IF EXISTS shard_cache;
DROP TABLE IF EXISTS schema_version;
