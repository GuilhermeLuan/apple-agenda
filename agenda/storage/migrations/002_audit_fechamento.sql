-- Migração 002 - fecha o ciclo da auditoria.
--
-- Por que existe: a 001 criou `audit_sem_update` permitindo apenas
-- `pending -> unknown`, com todas as outras colunas congeladas. Isso torna
-- impossível o fluxo exigido por 03 §6 e por 06 §8 (`AuditRepo.registrar_pending`
-- antes do PUT e `fechar_resultado` depois): qualquer `UPDATE ... SET
-- resultado = 'success'` morre com
--   sqlite3.IntegrityError: audit_log e somente inclusao; so pending -> unknown
-- e o snapshot de resultado (`http_status`, `etag`, `depois`) não pode ser gravado.
--
-- O que muda: a partir de `pending`, `resultado` pode ir para `success`,
-- `failed` ou `unknown`, e apenas as colunas de desfecho podem acompanhar.
-- Identidade e conteúdo original (`audit_id`, `ts`, `categoria`, `request_id`,
-- `token_id`, `agente`, `acao`, recurso, `calendar_id`, `alias`, `uid`, `antes`,
-- `idempotency_key`, `prev_hash`) continuam congelados, conferidos com IS.
-- Nenhuma coluna, tabela ou índice muda.

-- +migrate up

DROP TRIGGER audit_sem_update;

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

-- +migrate down

-- Volta ao gatilho da 001: só `pending -> unknown`, tudo o mais congelado.
DROP TRIGGER audit_sem_update;

CREATE TRIGGER audit_sem_update
BEFORE UPDATE ON audit_log
WHEN NOT (
        OLD.resultado = 'pending'
    AND NEW.resultado = 'unknown'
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
    AND NEW.http_status     IS OLD.http_status
    AND NEW.apple_status    IS OLD.apple_status
    AND NEW.etag            IS OLD.etag
    AND NEW.idempotency_key IS OLD.idempotency_key
    AND NEW.erro_codigo     IS OLD.erro_codigo
    AND NEW.duracao_ms      IS OLD.duracao_ms
    AND NEW.depois          IS OLD.depois
    AND NEW.prev_hash       IS OLD.prev_hash
)
BEGIN
    SELECT RAISE(ABORT, 'audit_log e somente inclusao; so pending -> unknown');
END;
