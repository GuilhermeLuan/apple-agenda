-- Migração 002 - idempotência única por (chave, token_id, rota).
-- Fonte: docs/04-contrato-api.md §4.12 e docs/05-dados.md §3/§9 (contrato
-- congelado: "a chave é única por (chave, token_id, rota)").
-- A 001 já foi aplicada em produção; por isso a PK é corrigida aqui, sem editar
-- a migração antiga (regra B10 de 07-definicao-de-pronto.md).

-- +migrate up

CREATE TABLE idempotency_nova (
    chave         TEXT NOT NULL,
    token_id      TEXT NOT NULL,
    rota          TEXT NOT NULL,
    body_hash     TEXT NOT NULL,
    status        INTEGER,
    resposta_json TEXT,
    criado_em     TEXT NOT NULL,
    expira_em     TEXT NOT NULL,
    PRIMARY KEY (chave, token_id, rota)
) STRICT;

INSERT INTO idempotency_nova (
    chave, token_id, rota, body_hash, status, resposta_json, criado_em, expira_em
)
SELECT chave, token_id, rota, body_hash, status, resposta_json, criado_em, expira_em
FROM idempotency;

DROP TABLE idempotency;
ALTER TABLE idempotency_nova RENAME TO idempotency;
CREATE INDEX idx_idem_expira ON idempotency (expira_em);

-- +migrate down

CREATE TABLE idempotency_antiga (
    chave         TEXT NOT NULL,
    token_id      TEXT NOT NULL,
    rota          TEXT NOT NULL,
    body_hash     TEXT NOT NULL,
    status        INTEGER,
    resposta_json TEXT,
    criado_em     TEXT NOT NULL,
    expira_em     TEXT NOT NULL,
    PRIMARY KEY (chave, token_id)
) STRICT;

INSERT OR REPLACE INTO idempotency_antiga (
    chave, token_id, rota, body_hash, status, resposta_json, criado_em, expira_em
)
SELECT chave, token_id, rota, body_hash, status, resposta_json, criado_em, expira_em
FROM idempotency
ORDER BY expira_em DESC;

DROP TABLE idempotency;
ALTER TABLE idempotency_antiga RENAME TO idempotency;
CREATE INDEX idx_idem_expira ON idempotency (expira_em);
