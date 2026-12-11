# 05 - Dados (Fase 1)

Base: `01-spec.md`, `02-seguranca.md`, `03-arquitetura.md`, `04-contrato-api.md`. **Documento de desenho: nenhum banco foi criado e nenhum DDL foi executado.** O que está aqui é contrato para Back, Dados e QA.

> Escrito pelo Líder em 11/12/2026 porque a especialidade de Dados estava bloqueada pelo limite dos modelos grátis, e **revisado por Dados no mesmo dia**: 7 bloqueios e 4 melhorias aplicados, 2 achados refutados por teste no SQLite 3.45.1 (ver seção 10). As decisões que dependem do usuário estão marcadas como **[decisão]**.

## 0. Escopo

Um único arquivo SQLite, `agenda.db`, em `./data/agenda.db` (relativo ao projeto e ao volume `./data` do compose). Nada de servidor de banco: o volume (1.000 eventos, um usuário) não paga o custo de um Postgres, e o serviço já usa um processo com threads. O caminho anterior `/var/lib/apple-agenda/` foi descartado para casar com `03 §6` e `06 §1`.

Três papéis no mesmo arquivo, com regras diferentes:

| Papel | Tabelas | Regime |
|---|---|---|
| Cache da Apple | `shard_cache`, `calendars`, `resources` | descartável; perder e reconstruir é aceitável |
| Credencial e idempotência | `tokens`, `idempotency` | precisa de backup; hash, nunca segredo em texto |
| Prova de escrita | `audit_log` | somente inclusão; retenção obrigatória |

## 1. Princípios

- **Cache não é fonte de verdade.** Toda linha de `resources` é cópia do `.ics` que a Apple entregou. Se o cache for perdido, um scan completo reconstrói tudo; nada se perde.
- **Banco não guarda segredo legível.** A senha da Apple não entra em tabela nenhuma (B1). Token só como hash.
- **Minimização de dado pessoal.** O cache guarda o `.ics` cru e mais nada. Título, local e notas **não** são copiados para colunas próprias, porque cada cópia é mais um lugar para vazar e mais um lugar para divergir do original (A10, LGPD).
- **UTC em tudo que é tempo.** Texto ISO 8601 com `Z`. O fuso só aparece na resposta, calculado na leitura.
- **Auditoria só cresce.** `INSERT` livre; `UPDATE` proibido por gatilho; `DELETE` só pelo purge.

## 2. Modelo

```mermaid
erDiagram
    CALENDARS ||--o{ RESOURCES : "tem"
    CALENDARS {
        text calendar_id PK
        text href
        text nome
        text tipo
        text cor
        integer somente_leitura
    }
    RESOURCES {
        text resource_id PK
        text calendar_id FK
        text href
        text kind
        text uid
        text etag
        blob raw_ics
        integer eh_recorrente
    }
    SHARD_CACHE {
        integer id PK
        text host
        text descoberto_em
    }
    TOKENS {
        text token_id PK
        blob token_hash
        text agente
        text escopos
        text expira_em
        text revogado_em
    }
    IDEMPOTENCY {
        text chave PK
        text token_id PK
        text body_hash
        integer status
        text resposta_json
        text expira_em
    }
    AUDIT_LOG {
        integer audit_id PK
        text ts
        text categoria
        text acao
        text resultado
        text antes
        text depois
    }
```

## 3. DDL inicial (migração 001)

```sql
-- pragmas de conexão, aplicados a cada conexão aberta
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = FULL;          -- auditoria acima de desempenho
PRAGMA trusted_schema = OFF;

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
CREATE TABLE calendars (
    calendar_id      TEXT PRIMARY KEY,          -- cal_ + 12 hex (5.7)
    href             TEXT NOT NULL UNIQUE,
    nome             TEXT NOT NULL,
    tipo             TEXT NOT NULL CHECK (tipo IN ('calendar', 'reminders')),
    cor              TEXT,
    somente_leitura  INTEGER NOT NULL DEFAULT 0 CHECK (somente_leitura IN (0, 1)),
    sincronizado_em  TEXT NOT NULL
) STRICT;
-- alias NAO fica aqui: vem da configuracao fechada, que mapeia alias -> href;
-- calendar_id e hash do href (5.7), entao o codigo resolve alias -> calendar_id sem tabela.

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
    PRIMARY KEY (chave, token_id, rota)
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

-- índices da migração 001 (justificativa e custo na seção 4)
CREATE INDEX idx_resources_uid      ON resources (calendar_id, uid);
CREATE INDEX idx_audit_ts           ON audit_log (ts);
CREATE INDEX idx_audit_categoria_ts ON audit_log (categoria, ts);
CREATE INDEX idx_idem_expira        ON idempotency (expira_em);

-- relógio: toda coluna de tempo é YYYY-MM-DDTHH:MM:SSZ, sem fração de segundo.
-- Sem isso a ordem lexicográfica mente quando existe fração.
-- O escritor normaliza (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) e o QA verifica.
```

Notas de tipo:

- `STRICT` é do SQLite 3.37+: o Python 3.12 do servidor traz 3.45 ou mais novo. Sem ele, uma coluna `TEXT` aceita `BLOB` em silêncio.
- `raw_ics` é `BLOB` e não `TEXT` para não sofrer decodificação: o `.ics` tem que voltar byte a byte no `PUT` com `If-Match`.
- `synchronous = FULL` custa um `fsync` por transação. Aceitável para escrita de agenda; se a medição mostrar que dói, a alternativa é `NORMAL` só para a conexão do cache, nunca para a do audit.
- `tokens.ultimo_uso_em` **não** é gravado em toda requisição. Isso transformaria leitura em escrita com `fsync`, serializaria as threads e daria `database is locked` sob 120 leituras/min. A gravação é no máximo a cada 60s por token, em conexão curta e best effort: falhou, ignora e segue o atendimento.
- Todo `*_em` segue o mesmo formato de `ts`, `YYYY-MM-DDTHH:MM:SSZ`, sem fração de segundo. `audit_log.ts` tem `CHECK` no DDL; nas outras colunas quem garante é o escritor único (`storage/db.py`), e o QA verifica com um teste de formato.
- `purge_ctx` é gravável por qualquer conexão e por isso o gatilho de `DELETE` é contornável por quem escreve código errado de propósito. Ele é guarda contra caminho acidental, não controle de acesso; o teste de aceite cobre a existência de um único ponto de purge.

## 4. Índices e o custo de cada um

Regra: nenhum índice sem consulta que o justifique, e nenhum índice que repita o que um `UNIQUE` já cria. Cinco índices explícitos na migração 001, e os demais vêm das restrições.

| Índice | Serve a | Custo |
|---|---|---|
| `tokens(token_hash)` UNIQUE (da restrição, não criado à mão) | autenticação em toda requisição | 32 bytes por token; ~10 tokens |
| `resources(calendar_id, uid)` | agrupar mestre + overrides e achar override órfão (03 §5.4) | ~60 bytes por evento; 1.000 eventos ≈ 60 KB |
| `audit_log(ts)` | F11 por período e purge por idade | ~30 bytes por linha; milhares de linhas em 90 dias |
| `audit_log(categoria, ts)` | purge com retenção diferente por categoria (90 e 30 dias) | segundo índice na tabela que mais cresce; sem ele, varredura completa diária |
| `idempotency(expira_em)` | purge de 24h | ~20 bytes por chave; poucas centenas |

Descartados de propósito, e por quê:

- `resources(calendar_id)` **redundante**: o prefixo esquerdo de `UNIQUE (calendar_id, href)` já atende a sincronização por calendário.
- `calendars(href)` **redundante**: já é `UNIQUE` na tabela.
- `resources(href)` separado: coberto por `UNIQUE (calendar_id, href)`.
- `audit_log(agente)`: filtro de F11 é sempre combinado com período, e agente tem baixa cardinalidade.
- `resources(dtstart)`: exigiria coluna de data, que é justamente a cópia de dado pessoal que a seção 1 evita. O filtro de data é local, depois do parse (03 §5.2).

## 5. Invariantes e gatilhos

```sql
-- auditoria não se edita. A única transição permitida é `pending` -> desfecho
-- (`success`, `failed` ou `unknown`): é o que o fluxo real faz depois da Apple
-- (03 §6) e o que o boot faz quando o processo caiu no meio de uma escrita.
-- Identidade e conteúdo original ficam congelados: cada coluna é conferida com
-- IS (comparação segura para NULL) e qualquer diferença trava o UPDATE.
-- Só `resultado` e as colunas de desfecho (`depois`, `http_status`,
-- `apple_status`, `etag`, `erro_codigo`, `duracao_ms`) podem ser gravadas junto,
-- porque o fechamento acontece num único UPDATE (02 §6.1).
-- Proibido: `success` -> `failed`, `failed` -> `success`, e qualquer UPDATE em
-- linha já fechada (OLD.resultado precisa ser 'pending').
-- Correção de 11/12: a versão anterior só aceitava `pending -> unknown`, o que
-- impedia registrar o resultado final de qualquer escrita.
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

-- shard_cache aceita uma linha: INSERT comum não entra duas vezes.
-- A renovação é UPSERT, INSERT ... ON CONFLICT(id) DO UPDATE.
-- Correção de 11/12: no SQLite 3.45.1 o gatilho BEFORE INSERT dispara ANTES
-- da resolução do ON CONFLICT, então `WHEN EXISTS (...)` sozinho também
-- abortava o UPSERT de renovação do host (IntegrityError). A condição
-- `NEW.id <> 1` mantém o UPSERT funcionando e ainda barra uma segunda linha;
-- repetir o id 1 com INSERT comum esbarra no UNIQUE da chave primária.
CREATE TRIGGER shard_uma_linha
BEFORE INSERT ON shard_cache
WHEN EXISTS (SELECT 1 FROM shard_cache) AND NEW.id <> 1
BEGIN
    SELECT RAISE(ABORT, 'shard_cache aceita uma linha; use UPSERT');
END;
```

Invariantes que o código garante e o QA testa:

| Invariante | Como se verifica |
|---|---|
| Nenhum segredo em tabela | `SELECT` em todas as colunas procurando o valor da senha de app e o token em texto; teste automatizado no CI |
| Token só como hash | inserir token e conferir que o texto original não aparece em nenhuma coluna nem no arquivo do banco (`strings`) |
| `audit_log` sem `UPDATE` | `pending` → `success`, `pending` → `failed` e `pending` → `unknown` passam; `acao` ou `antes` junto com o fechamento aborta; `success` → `failed`, `failed` → `success` e qualquer `UPDATE` em linha fechada abortam |
| `raw_ics` volta idêntico | gravar, ler e comparar `sha256` do blob com o que veio da Apple |
| Idempotência é por token | mesma chave, tokens diferentes, duas criações distintas |
| Cache é descartável | apagar `resources` e `calendars`, religar: o scan completo reconstrói os ids (5.7) |
| Uma linha em `shard_cache` | segundo `INSERT` comum aborta; o `UPSERT` de renovação passa |
| `ts` no formato certo | inserir com fração de segundo e esperar falha do `CHECK` |

Sobre o gatilho de delete: ele protege contra caminho de código errado, não contra quem tem o arquivo e root. A segurança já registra isso em §6.2; um banco local não tem usuário de banco separado, então o limite é o sistema de arquivos.

## 6. Migração

- **Versionada e para frente.** `schema_version` guarda a última aplicada. O app compara com a versão que conhece: banco mais novo que o código → **não sobe** e registra erro (falha fechada). Banco mais velho → aplica as migrações pendentes em ordem.
- **Cada migração tem volta atrás.** Arquivo `NNN_nome.sql` com `-- +migrate up` e `-- +migrate down`. Volta atrás que destruiria dado de auditoria não existe: nesse caso o `down` é proibido por escrito, e a saída é restaurar o backup.
- **Teste antes em cópia.** Copiar `agenda.db`, aplicar no arquivo de teste, rodar as consultas da seção 9, comparar contagens. Só então aplicar no banco real.
- **Backup antes de migrar.** Com o serviço parado, pela API de backup do Python, que é a única disponível (não existe `sqlite3` de linha de comando neste servidor):

```python
src = sqlite3.connect("file:/var/lib/apple-agenda/agenda.db?mode=ro", uri=True)
dst = sqlite3.connect(f"/var/lib/apple-agenda/backup-{data}.db")
src.backup(dst); dst.close(); src.close()
```

`Connection.backup()` e não `cp`: com WAL, copiar o arquivo pega estado inconsistente. Depois do backup, `PRAGMA quick_check` pela mesma conexão Python; resultado diferente de `ok` cancela a migração.
- **Janela.** Serviço parado (`systemctl stop`), migração, `PRAGMA quick_check`, subir. Sem migração em quente na v1.

## 7. Retenção e purge

Uma rotina, no boot e a cada 24h, em lotes, nunca numa transação que segure o write lock pela exclusão inteira:

```sql
-- por lote, com pausa entre lotes; o purge_ctx fica marcado só dentro do lote
BEGIN IMMEDIATE;
INSERT INTO purge_ctx (id) VALUES (1);

DELETE FROM idempotency WHERE expira_em < :agora;
DELETE FROM audit_log  WHERE categoria IN ('leitura', 'autenticacao') AND ts < :agora_menos_30d;
DELETE FROM audit_log  WHERE categoria IN ('escrita', 'admin')            AND ts < :agora_menos_90d;

DELETE FROM purge_ctx;
COMMIT;
```

O `DELETE` da auditoria vai em lotes de até 500 linhas (`... LIMIT 500` dentro de `DELETE` com subconsulta por `audit_id`), com 200 ms de pausa entre lotes, para não segurar o write lock numa única exclusão grande nem fazer as escrituras de agenda esperarem. O laço termina quando um lote apaga menos de 500.

| Dado | Retenção | Origem |
|---|---|---|
| Escrita e administração | 90 dias | D5 da spec |
| Leitura e falha de autenticação | 30 dias | segurança §6.1 |
| Idempotência | 24h | 5.6 da arquitetura |
| Cache (`resources`, `calendars`) | sem prazo; descartável | 5.2 |
| `tokens` | até revogar ou expirar; linha fica para a auditoria não perder o nome do agente | segurança §3.1 |

A execução do purge vai para o log operacional, não para o audit (não criar recursão). Token revogado não é apagado: `revogado_em` preenchido, `token_hash` mantido para o histórico, e a autenticação rejeita.

## 8. Volume e capacidade

| Item | Estimativa | Base |
|---|---|---|
| Eventos em cache | 1.000 | spec |
| Tamanho médio de `.ics` | 1,5 a 4 KiB | evento com título, local e descrição |
| Cache total | 2 a 4 MB | 1.000 × 4 KiB |
| Audit de escrita | ~50 linhas/dia, snapshot de até 64 KiB | uso pessoal; 90 dias ≈ 4.500 linhas, no pior caso ~250 MB, no caso real muito menos |
| Audit de leitura | ~500/dia, sem conteúdo de evento | 30 dias ≈ 15.000 linhas, poucos MB |
| Arquivo total | abaixo de 300 MB no pior caso | cabe em disco local sem decisão extra |

Se o audit crescer acima disso, o caminho é arquivo separado (`audit.db`) e não mudar de banco. **[decisão]** DS5, backup: o da segurança pede decisão do usuário sobre cifrar ou excluir o audit do backup.

## 9. Consultas críticas

**F1, listar calendários** (só os que o token pode ler). O alias não é coluna: vem da configuração, que mapeia alias → href, e `calendar_id` é o hash desse href (03 §5.7). Então o código monta a lista de ids antes da consulta:

```sql
SELECT calendar_id, nome, tipo, cor, somente_leitura
FROM calendars
WHERE calendar_id IN (:ids_resolvidos_da_config)
ORDER BY nome;
```

**Sincronização por etag** (5.2), com o mapa href → etag que veio do `PROPFIND`:

```sql
SELECT resource_id, href, etag FROM resources WHERE calendar_id = :cal;
-- remover do cache o href que não veio no PROPFIND
DELETE FROM resources WHERE calendar_id = :cal AND href IN (:sumidos);
```

**F11, auditoria por período**, com paginação por cursor. O cursor é o próprio `audit_id` (inteiro autoincrement), que é único, estável e não repete linha nem pula. Na API, o cursor é opaco e carrega `audit_id` + fingerprint dos filtros (`from,to,agent,action`); o SQL usa só o id. Ordenar por `audit_id` em vez de `ts` custa um `TEMP B-TREE` porque o índice é `(categoria, ts)`; com o volume real (≈15 mil linhas em 30 dias) isso não aparece, e a ordem passa a ser de inserção, o que é imune a relógio corrigido para trás. Se o volume crescer, a saída é ordenar por `ts DESC, audit_id DESC` e voltar ao cursor composto.

```sql
SELECT audit_id, ts, agente, acao, recurso_tipo, recurso_id, calendar_id,
       alias, uid, resultado, request_id, antes, depois
FROM audit_log
WHERE categoria = 'escrita'
  AND resultado IN ('success', 'failed', 'unknown')   -- 'pending' nao e resultado de API (04 §4.9)
  AND ts >= :de AND ts < :ate
  AND (:agente IS NULL OR agente = :agente)
  AND (:acao   IS NULL OR acao   = :acao)
  AND (:cursor_id IS NULL OR audit_id < :cursor_id)
ORDER BY audit_id DESC
LIMIT :limit_mais_um;
```

`antes` e `depois` guardam o snapshot completo no banco; a resposta da API monta `summary_before` e `summary_after` só com título, início e fim, porque nota é dado pessoal (segurança §6.1).

**Autenticação:**

```sql
SELECT token_id, agente, escopos, expira_em, revogado_em
FROM tokens
WHERE token_hash = :sha256_do_apresentado;
```

Comparação de hash com `hmac.compare_digest` no código, nunca `=`.

**Idempotência, os quatro casos.** O `status` é a diferença entre "ainda voando" e "terminou":

```sql
-- 1. existe, mesmo corpo, terminou -> replay da resposta original
SELECT status, resposta_json FROM idempotency
WHERE chave = :chave AND token_id = :token_id AND rota = :rota AND body_hash = :hash
  AND status IS NOT NULL;

-- 2. existe, mesmo corpo, status NULL -> em voo ou orfao de crash
--    resposta: 409 IDEMPOTENCIA_EM_VOO se criado_em <= 5 min;
--    se > 5 min, 503 CONFIRMACAO_PENDENTE; nunca replay vazio
SELECT criado_em FROM idempotency
WHERE chave = :chave AND token_id = :token_id AND rota = :rota AND body_hash = :hash
  AND status IS NULL;

-- 3. existe com corpo diferente na mesma rota -> 409 IDEMPOTENCIA_CONFLITANTE
SELECT 1 FROM idempotency
WHERE chave = :chave AND token_id = :token_id AND rota = :rota
  AND body_hash <> :hash;

-- 4. não existe -> reservar antes de chamar a Apple
INSERT INTO idempotency (chave, token_id, rota, body_hash, status, criado_em, expira_em)
VALUES (:chave, :token_id, :rota, :hash, NULL, :agora, :agora_mais_24h);
```

A linha é reservada **antes** do `PUT` na Apple, com `status` NULL, para que duas requisições simultâneas com a mesma chave não criem dois eventos. Resposta concluída grava `status`, `resposta_json` e `expira_em` renovado. Linha órfã de crash (processo caiu com `status` NULL e `criado_em` acima de 5 minutos) é marcada com `status=503` e `resposta_json` de `CONFIRMACAO_PENDENTE` no boot; o audit dessa linha fica `unknown`. O agente consulta o id antes de decidir repetir, porque o PUT pode ter sido aplicado.

## 10. Registro da revisão de Dados (11/12/2026)

O que foi corrigido ou refutado, para não voltar atrás sem motivo:

| Achado | Resultado |
|---|---|
| Gatilho bloqueava `pending` → `unknown` no boot | **corrigido**: gatilho libera só essa transição, com as outras colunas travadas |
| `CREATE INDEX` prometidos e ausentes do DDL | **corrigido**: 4 índices explícitos na migração 001, tabela da seção 4 alinhada |
| Backup e `quick_check` por CLI `sqlite3` | **corrigido**: não existe CLI neste servidor (só o módulo Python 3.45.1); agora `Connection.backup()` e `PRAGMA quick_check` |
| Idempotência devolvia replay vazio com `status` NULL | **corrigido**: quatro casos separados, `status NULL` vira 409 `IDEMPOTENCIA_EM_VOO`; linha órfã de crash vira `status=503` + `CONFIRMACAO_PENDENTE` e audit `unknown` no boot |
| `ultimo_uso_em` em toda requisição virava escrita com `fsync` | **corrigido**: no máximo a cada 60s, best effort |
| Purge numa transação única segurava o write lock | **corrigido**: lotes de 500 com pausa de 200 ms |
| `ts` TEXT sem `CHECK` de formato | **corrigido**: `CHECK` no `audit_log.ts` e regra única para todo `*_em` |
| F11 devolvia `pending`, fora do enum do contrato | **corrigido**: filtro `resultado IN ('success','failed','unknown')` |
| `resources(calendar_id)` redundante | **aceito**: não é criado; o prefixo de `UNIQUE (calendar_id, href)` atende |
| `calendars.alias` duplicava a config e envelhecia | **aceito**: coluna removida; alias é resolvido da config na leitura |
| `purge_ctx` contornável por qualquer conexão | **aceito como risco residual**: guarda contra caminho acidental, não controle de acesso; um único ponto de purge e teste de aceite |
| Gatilho `shard_uma_linha` quebraria o `UPSERT` de renovação do shard | **refutado por teste**: no SQLite 3.45.1 o conflito de chave é resolvido antes do gatilho, e `INSERT ... ON CONFLICT(id) DO UPDATE` passa. O gatilho fica, e continua bloqueando `INSERT` comum duplicado |

## 11. Pendências e decisões

| Item | Dono | Estado |
|---|---|---|
| Revisão deste documento pela especialidade de Dados | Dados | feito em 11/12/2026: 7 bloqueios aplicados, 4 melhorias aplicadas, 2 refutadas com teste |
| Divergência de 02 §6.3 ("cache só em memória") com 03 §5.2 e este documento | Segurança | texto corrigido pelo Líder em 11/12/2026 |
| DS1: usuário Unix do serviço (`agenda` ou `openbot`) | usuário | aberto; define permissões dos arquivos 600 |
| DS5: backup do banco e do audit (cifrar, excluir ou nenhum) | usuário | aberto |
| Escrita do `storage/db.py` conforme o DDL | Back | espera ordem de início da programação |
