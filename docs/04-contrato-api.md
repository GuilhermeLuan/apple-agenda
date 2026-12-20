# 04 - Contrato da API v1

Base: `01-spec.md` e `03-arquitetura.md`. Contrato fechado para implementação. Rotas marcadas **v1.1** não entram na primeira entrega.

## 1. Convenções

| Item | Regra |
|---|---|
| Base URL | `http://127.0.0.1:8787` |
| Versão | Prefixo `/v1`; a versão é o caminho, sem header. |
| Auth | `Authorization: Bearer <token>` em todas as rotas |
| Corpo | JSON UTF-8, `Content-Type: application/json`; máximo 64 KB; outro tipo, 415 |
| Datas | ISO 8601 com offset ou `Z`; dia inteiro em `YYYY-MM-DD`; ano 1970-2100; duração máxima de 366 dias |
| Fuso padrão | `America/Sao_Paulo` quando `tz` não é enviado |
| IDs | Opacos e estáveis (`cal_`, `evt_`, `rem_`); não parsear fora do servidor |
| `revision` | ETag da Apple **verbatim**, incluindo as aspas; enviar em `If-Match` |
| Escrita | `Idempotency-Key` de 8 a 128 caracteres nos POST de criação |
| Rastreio | `X-Request-Id` do cliente é ignorado; o servidor sempre gera `request_id` e devolve no envelope e no header `X-Request-Id` |
| Sucesso | `{"ok": true, "data": ..., "meta": ..., "request_id": "..."}`; `meta` é omitido quando vazio |
| Erro | `{"ok": false, "error": {"code", "message", "details"}, "request_id": "..."}` |

Envelope de erro:

```json
{
  "ok": false,
  "error": {
    "code": "JANELA_EXCEDIDA",
    "message": "O período máximo por consulta é de 90 dias.",
    "details": {"from": "2026-01-01", "to": "2026-06-01", "dias": 151}
  },
  "request_id": "req_01J9Z8K3"
}
```

Resposta: `Content-Type: application/json; charset=utf-8`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'`, `X-Request-Id`. Sem CORS.

`X-API-Version` não existe na v1: só há uma versão, o prefixo `/v1` já a identifica, e um header não validado seria promessa falsa.

### 1.1 `details`

`details` é um objeto JSON plano e opcional. Só aparece nos códigos abaixo; nos demais, é omitido, nunca enviado como `{}`. As chaves são fixas na v1 e não ecoam valor cru, corpo da Apple, token ou stack.

| Código | Chaves estáveis |
|---|---|
| `PARAMETROS_OBRIGATORIOS` | `campos`: lista de nomes ausentes |
| `JANELA_EXCEDIDA` | `from`, `to` (ISO 8601) e `dias` (inteiro) |
| `CONFIRMACAO_OBRIGATORIA` | `campo` (`confirm_uid`) e `motivo` (`ausente`/`diferente`) |
| `VALIDACAO_FALHOU` | `campos`: lista de `{"campo": "...", "motivo": "..."}`; motivo curto, sem ecoar valor |
| `EVENTO_NAO_ENCONTRADO` | `id`: id pedido |
| `LEMBRETE_NAO_ENCONTRADO` | `id`: id pedido |
| `CALENDARIO_NAO_ENCONTRADO` | `id`: id pedido |
| `EDICAO_BLOQUEADA` | `motivo`: `convidados`, `propriedade` ou `serie` |
| `RRULE_NAO_SUPORTADA` | `items`: lista de `{"event_id": id ou null, "rule": "..."}` |
| `RECORRENCIA_NAO_SUPORTADA` | `forma`: `RDATE` ou `THISANDFUTURE` |
| `PRECONDICAO_FALHOU` | `motivo`: `etag` ou `uid` |
| `CONFIRMACAO_PENDENTE` | `id` e `uid`: string ou null; um deles pode ser null |

Nos códigos da tabela, `details` vem sempre, com as chaves indicadas; `CONFIRMACAO_PENDENTE` usa `null` quando não conhece o valor.

## 2. Escopos

Formato: `<recurso>:<alias>:<ação>` (fonte: `02-seguranca.md` §3.2).

| Parte | Valores |
|---|---|
| Recurso | `events`, `reminders` |
| Alias | `pessoal`, `trabalho`, `faculdade`, `estudos`, `lembretes` (canônicos; o nome exibido no iCloud é configurado por `AGENDA_ALIAS_<ALIAS>`) |
| Ação | `read`, `create`, `update`, `delete` |

Escopo separado: `audit:read`, só para token de operador.
`GET /v1/health` não exige escopo: qualquer token válido basta.

| Exemplo | Permite |
|---|---|
| `events:pessoal:read` | Ler o calendário Pessoal |
| `events:trabalho:create` | Criar no Trabalho, sem ler os demais |
| `events:faculdade:update` | Editar no Faculdade, sem apagar |
| `events:estudos:delete` | Apagar no Estudos, com confirmação e ETag |
| `reminders:lembretes:create` | Criar lembrete na lista Lembretes |
| `audit:read` | Consultar o log de auditoria, somente leitura |

Regras: default deny, sem `*`; presets de leitura (todos os `read`), escrita
(`read` + `create` + `update`, **sem** `delete`) e exclusão (`delete` **e** `read`,
porque apagar exige ETag). O CLI expande `--preset`/`--todos` em escopos
concretos; não há curinga armazenado. Ação sem escopo, ou alias fora do escopo,
recebe 403; alias inexistente recebe 404. Nome do agente na auditoria vem do
token, nunca do corpo.

## 3. Rotas

A coluna **Ação** é a `<ação>` dentro de `<recurso>:<alias>:<ação>`. Saúde não
tem ação; auditoria usa `audit:read`.

| Versão | Método | Caminho | Ação | Entrada | Saída | Erros principais |
|---|---|---|---|---|---|---|
| v1 | GET | `/v1/health` | — | — | status, versão, checks | 401, 503 |
| v1 | GET | `/v1/calendars` | read | — | calendários e listas permitidos | 401, 403, 503 |
| v1 | GET | `/v1/events` | read | `from`, `to`, `tz`, `calendar_id` | ocorrências expandidas | 400, 401, 403, 404, 422, 429, 503 |
| v1 | GET | `/v1/events/{id}` | read | `tz` | evento ou ocorrência completo | 401, 403, 404, 422, 429, 503 |
| v1 | POST | `/v1/events` | create | JSON + `Idempotency-Key` | evento completo + `Location` | 400, 401, 403, 404, 409, 412, 415, 422, 429, 503 |
| v1 | GET | `/v1/reminders` | read | `list_id`, `tz`, `limit` | lembretes pendentes | 400, 401, 403, 404, 422, 429, 503 |
| v1 | POST | `/v1/reminders` | create | JSON + `Idempotency-Key` | lembrete completo + `Location` | 400, 401, 403, 404, 409, 412, 415, 422, 429, 503 |
| v1 | POST | `/v1/reminders/{id}/complete` | update | `{}` | lembrete completo + `meta` | 400, 401, 403, 404, 415, 429, 503 |
| v1 | GET | `/v1/audit` | audit:read | `from`, `to`, `agent`, `action`, `limit`, `cursor` | registros | 400, 401, 403, 429, 503 |
| v1.1 | PATCH | `/v1/events/{id}` | update | campos parciais, `If-Match`, `scope` | evento completo | 400, 401, 403, 404, 409, 412, 415, 422, 428, 429, 503 |
| v1.1 | DELETE | `/v1/events/{id}` | delete + read | `If-Match`, corpo com `confirm_uid`, `scope` | evento removido + overrides | 400, 401, 403, 404, 409, 412, 415, 422, 428, 429, 503 |

Além dos erros da tabela, qualquer rota pode devolver `429 LIMITE_REQUISICOES` (com `Retry-After`) e `500 ERRO_INTERNO`. Leitura que depende da Apple pode devolver `503 APPLE_INDISPONIVEL`, `503 CREDENCIAL_APPLE_INVALIDA` ou `503 SERVICO_SOBRECARGA`.

## 4. Detalhe por rota

### 4.1 GET /v1/health

Qualquer token válido; não exige escopo. Requisição:

```http
GET /v1/health HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200`:

```json
{
  "ok": true,
  "data": {
    "status": "ok",
    "version": "1.0.0",
    "server_time": "2026-12-11T12:00:00Z",
    "checks": {
      "database": {"status": "ok"},
      "apple_credential": {"status": "ok", "checked_at": "2026-12-11T11:55:00Z"},
      "caldav": {"status": "ok", "shard": "p171-caldav.icloud.com", "latency_ms": 143}
    }
  },
  "request_id": "req_01J9Z8K3"
}
```

Degradado ainda é `200`, com motivo:

```json
{"ok": true, "data": {"status": "degraded", "version": "1.0.0", "checks": {"apple_credential": {"status": "error", "message": "Credencial recusada pela Apple"}, "caldav": {"status": "error", "message": "Sem conexão com o shard"}}}, "request_id": "req_01J9Z8K4"}
```

Erro principal: `503 BANCO_INDISPONIVEL` se o SQLite não abrir. Nunca devolve senha ou token.

Cada item de `checks` tem `status` `ok`, `error` ou `unknown`. `unknown` significa
"ainda não verificado" e só aparece na v1 antes de a verificação ativa de 5
minutos rodar; depois disso, ou é `ok`, ou é `error` com `message` em uma linha.

O endpoint não chama a Apple: devolve o resultado da última verificação (ciclo de 5 min ou CLI `healthcheck`), por isso responde em menos de 1s.

### 4.2 GET /v1/calendars

Exige ao menos um `events:<alias>:read` ou `reminders:<alias>:read`. Devolve só os aliases permitidos; sem lista parcial dos demais.

```http
GET /v1/calendars HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200`:

```json
{
  "ok": true,
  "data": {
    "items": [
      {"id": "cal_7f3a91c2b4de", "name": "Pessoal", "type": "calendar", "color": "#1E90FF", "read_only": false},
      {"id": "cal_2c8d40e6a1b9", "name": "Lembretes", "type": "reminders", "read_only": false}
    ]
  },
  "request_id": "req_01J9Z8K5"
}
```

Erro principal: `503 APPLE_INDISPONIVEL` (sem lista parcial). Token sem nenhum `read`: `403 ESCOPO_INSUFICIENTE`.

### 4.3 GET /v1/events

Parâmetros:

| Nome | Obrigatório | Regra |
|---|---|---|
| `from` | sim | `YYYY-MM-DD`, inclusivo, no fuso `tz` |
| `to` | sim | `YYYY-MM-DD`, inclusivo; `to - from + 1 <= 90` dias |
| `tz` | não | IANA; padrão `America/Sao_Paulo` |
| `calendar_id` | não | filtra um calendário de eventos |

```http
GET /v1/events?from=2026-12-11&to=2026-12-17&tz=America/Sao_Paulo HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200` (trecho; ocorrências da mesma série têm ids próprios):

```json
{
  "ok": true,
  "data": {
    "window": {"from": "2026-12-11", "to": "2026-12-17", "timezone": "America/Sao_Paulo"},
    "count": 2,
    "items": [
      {
        "id": "evt_4b1c9e0a7d2f6c3581a0e4b7_20261215T170000Z",
        "uid": "3F2504E0-4F89-11D3-9A0C-0305E82C3301",
        "calendar_id": "cal_7f3a91c2b4de",
        "title": "Reunião de arquitetura",
        "start": "2026-12-15T17:00:00Z",
        "end": "2026-12-15T18:00:00Z",
        "start_local": "2026-12-15T14:00:00-03:00",
        "end_local": "2026-12-15T15:00:00-03:00",
        "timezone": "America/Sao_Paulo",
        "all_day": false,
        "location": "Sala 2",
        "notes": "Levar o contrato da API.",
        "status": "confirmed",
        "recurrence": {
          "rule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4",
          "series_id": "evt_4b1c9e0a7d2f6c3581a0e4b7",
          "occurrence_id": "2026-12-15T17:00:00Z"
        },
        "revision": "\"etag-abc123\"",
        "updated_at": "2026-12-11T12:00:00Z"
      },
      {
        "id": "evt_9a02f1c7d8e34b605a1c2d3e",
        "uid": "A1B2C3D4-0000-4000-8000-000000000002",
        "calendar_id": "cal_7f3a91c2b4de",
        "title": "Feriado",
        "start": "2026-12-17",
        "end": "2026-12-18",
        "start_local": "2026-12-17",
        "end_local": "2026-12-18",
        "timezone": "America/Sao_Paulo",
        "all_day": true,
        "location": null,
        "notes": null,
        "status": "confirmed",
        "recurrence": null,
        "revision": "\"etag-def456\"",
        "updated_at": "2026-12-10T09:00:00Z"
      }
    ]
  },
  "request_id": "req_01J9Z8K6"
}
```

Erros principais:
- `400 JANELA_EXCEDIDA` acima de 90 dias.
- `404 CALENDARIO_NAO_ENCONTRADO` para `calendar_id` inexistente ou que não seja calendário de eventos.
- `422 FUSO_INVALIDO`.
- `422 RRULE_NAO_SUPORTADA` com `details.items = [{"event_id": "...", "rule": "..."}]`; nada parcial.
- `422 RECORRENCIA_NAO_SUPORTADA` para `RDATE` ou `RECURRENCE-ID;RANGE=THISANDFUTURE`.
- `422 RESULTADO_MUITO_GRANDE` acima de 1.000 ocorrências **ou** de 1 MiB de resposta; nunca trunca.
- `503 APPLE_INDISPONIVEL`.

Ocorrência cancelada (`RECURRENCE-ID` com `STATUS:CANCELLED`) é **omitida desta lista**, porque não é compromisso na agenda. Ela continua existindo no recurso e aparece em `GET /v1/events/{id}` com `status: "CANCELLED"`, para quem precisa auditar o que sumiu. `meta` não tem campo de truncamento: se passar do teto, é `422`.

Hora que não existe no fuso (salto do horário de verão) desloca para frente e hora ambígua usa a primeira ocorrência (`fold=0`), como fixa o `03` §5.5.

### 4.4 GET /v1/events/{id}

`id` aceita evento único, mestre de série ou ocorrência (`evt_..._20261215T170000Z`). Parâmetro `tz` opcional.

```http
GET /v1/events/evt_9a02f1c7d8e34b605a1c2d3e?tz=America/Sao_Paulo HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200` (exemplo reduzido; a resposta real traz o objeto completo de 4.3):

```json
{
  "ok": true,
  "data": {
    "id": "evt_9a02f1c7d8e34b605a1c2d3e",
    "calendar_id": "cal_7f3a91c2b4de",
    "title": "Feriado",
    "start": "2026-12-17",
    "end": "2026-12-18",
    "all_day": true,
    "timezone": "America/Sao_Paulo",
    "recurrence": null,
    "revision": "\"etag-def456\""
  },
  "request_id": "req_01J9Z8K7"
}
```

Erro principal:

```json
{"ok": false, "error": {"code": "EVENTO_NAO_ENCONTRADO", "message": "Evento não encontrado.", "details": {"id": "evt_naoexiste"}}, "request_id": "req_01J9Z8K7B"}
```

### 4.5 POST /v1/events

Cabeçalhos: `Idempotency-Key: <8-128 caracteres>` obrigatório.

```http
POST /v1/events HTTP/1.1
Authorization: Bearer <token>
Content-Type: application/json
Idempotency-Key: 5f0c2a7e-9d41-4b8a-b3c6-1e2d4f6a8b0c
```

Corpo:

```json
{
  "calendar_id": "cal_7f3a91c2b4de",
  "title": "Reunião de arquitetura",
  "start": "2026-12-15T14:00:00-03:00",
  "end": "2026-12-15T15:00:00-03:00",
  "timezone": "America/Sao_Paulo",
  "all_day": false,
  "location": "Sala 2",
  "notes": "Levar o contrato da API.",
  "recurrence": {"rule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4"}
}
```

`recurrence.rule` aceita o subconjunto do ADR-004: `FREQ=DAILY/WEEKLY/MONTHLY/YEARLY`, `INTERVAL`, `COUNT`/`UNTIL`, `BYDAY` e `WKST=MO`. `RDATE` e `RECURRENCE-ID;RANGE=THISANDFUTURE` não entram na v1 e retornam `422 RECORRENCIA_NAO_SUPORTADA`; outras propriedades retornam `422 RRULE_NAO_SUPORTADA`. O servidor envia `If-None-Match: *` no PUT à Apple; se o UID já existir, retorna `412 PRECONDICAO_FALHOU` e não sobrescreve.

Resposta `201` com header `Location: /v1/events/{id}` e o evento completo (mesmo schema de 4.3):

```json
{
  "ok": true,
  "data": {
    "id": "evt_4b1c9e0a7d2f6c3581a0e4b7",
    "uid": "3F2504E0-4F89-11D3-9A0C-0305E82C3301",
    "calendar_id": "cal_7f3a91c2b4de",
    "title": "Reunião de arquitetura",
    "start": "2026-12-15T17:00:00Z",
    "end": "2026-12-15T18:00:00Z",
    "start_local": "2026-12-15T14:00:00-03:00",
    "end_local": "2026-12-15T15:00:00-03:00",
    "timezone": "America/Sao_Paulo",
    "all_day": false,
    "location": "Sala 2",
    "notes": "Levar o contrato da API.",
    "status": "confirmed",
    "recurrence": {"rule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4", "series_id": "evt_4b1c9e0a7d2f6c3581a0e4b7", "occurrence_id": null},
    "revision": "\"etag-new1\"",
    "updated_at": "2026-12-11T12:00:00Z"
  },
  "request_id": "req_01J9Z8KC"
}
```

Erros principais:
- `400 PARAMETROS_OBRIGATORIOS`/`400 VALIDACAO_FALHOU` para campo ausente ou inválido (título vazio, `end` antes de `start`).
- `404 CALENDARIO_NAO_ENCONTRADO`.
- `409 IDEMPOTENCIA_CONFLITANTE`/`409 IDEMPOTENCIA_EM_VOO` (ver 4.12).
- `412 PRECONDICAO_FALHOU` se o UID gerado colidir; o servidor não sobrescreve.
- `422 FUSO_INVALIDO`, `422 RRULE_NAO_SUPORTADA`, `422 RECORRENCIA_NAO_SUPORTADA`.
- `503 APPLE_INDISPONIVEL` só quando nada foi escrito; `503 CONFIRMACAO_PENDENTE` quando o PUT pode ter sido aplicado, com `details.id` e `details.uid` (null se desconhecido).

### 4.6 GET /v1/reminders

Parâmetros: `list_id` (opcional), `tz` (opcional), `limit` (padrão 100, máximo 500). Só pendentes.

```http
GET /v1/reminders?tz=America/Sao_Paulo&limit=100 HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200`:

```json
{
  "ok": true,
  "data": {
    "items": [
      {
        "id": "rem_6d1f0a9c3b7e5284a1c0d9f2",
        "uid": "B7E1C2D3-0000-4000-8000-000000000003",
        "list_id": "cal_2c8d40e6a1b9",
        "title": "Pagar conta de luz",
        "due": "2026-12-12T21:00:00Z",
        "due_local": "2026-12-12T18:00:00-03:00",
        "completed": false,
        "completed_at": null,
        "notes": null,
        "priority": 5,
        "revision": "\"etag-ghi789\""
      }
    ],
    "count": 1
  },
  "meta": {"total": 1, "has_more": false},
  "request_id": "req_01J9Z8K8"
}
```

Sem vencimento: `"due": null, "due_local": null`, ordenado ao fim. `meta.total` é o total de pendentes; `meta.has_more` indica se há mais que o `limit`. O máximo de 500 é o volume do aceite (`01-spec.md` §5); a resposta ainda respeita 1 MiB e devolve `422 RESULTADO_MUITO_GRANDE` se passar.

Erros principais: `404 CALENDARIO_NAO_ENCONTRADO` para `list_id` inválido, `422 FUSO_INVALIDO` e `503 APPLE_INDISPONIVEL`.

### 4.7 POST /v1/reminders

Cabeçalhos: `Idempotency-Key: <8-128 caracteres>` obrigatório.

```http
POST /v1/reminders HTTP/1.1
Authorization: Bearer <token>
Content-Type: application/json
Idempotency-Key: 8b1e4d2a-6c3f-4a9d-9e0b-2f5a7c1d3e46
```

Corpo:

```json
{
  "list_id": "cal_2c8d40e6a1b9",
  "title": "Pagar conta de luz",
  "due": "2026-12-12T18:00:00-03:00",
  "notes": "Valor: R$ 180,00",
  "priority": 5
}
```

Resposta `201` com `Location: /v1/reminders/{id}` e o lembrete completo (mesmo schema de 4.6):

```json
{
  "ok": true,
  "data": {
    "id": "rem_6d1f0a9c3b7e5284a1c0d9f2",
    "uid": "B7E1C2D3-0000-4000-8000-000000000003",
    "list_id": "cal_2c8d40e6a1b9",
    "title": "Pagar conta de luz",
    "due": "2026-12-12T21:00:00Z",
    "due_local": "2026-12-12T18:00:00-03:00",
    "completed": false,
    "completed_at": null,
    "notes": "Valor: R$ 180,00",
    "priority": 5,
    "revision": "\"etag-new2\""
  },
  "request_id": "req_01J9Z8KD"
}
```

`list_id` pode ser omitido se existir exatamente uma lista de lembretes; com zero ou mais de uma, `400 PARAMETROS_OBRIGATORIOS`.

Erros principais: `400 VALIDACAO_FALHOU` sem título; `404 CALENDARIO_NAO_ENCONTRADO` para `list_id` inválido; `409 IDEMPOTENCIA_*`; `412 PRECONDICAO_FALHOU` em colisão de UID; `422 FUSO_INVALIDO` em `due` sem offset válido; `503 APPLE_INDISPONIVEL`/`503 CONFIRMACAO_PENDENTE` como em 4.5.

### 4.8 POST /v1/reminders/{id}/complete

```http
POST /v1/reminders/rem_6d1f0a9c3b7e5284a1c0d9f2/complete HTTP/1.1
Authorization: Bearer <token>
Content-Type: application/json

{}
```

Corpo vazio `{}`. Corpo não vazio ou `Content-Type` diferente de JSON: `400 VALIDACAO_FALHOU`/`415 TIPO_CONTEUDO_INVALIDO`. Idempotente por natureza.

Resposta `200` com o lembrete completo e `meta.already_completed`:

```json
{
  "ok": true,
  "data": {
    "id": "rem_6d1f0a9c3b7e5284a1c0d9f2",
    "uid": "B7E1C2D3-0000-4000-8000-000000000003",
    "list_id": "cal_2c8d40e6a1b9",
    "title": "Pagar conta de luz",
    "due": "2026-12-12T21:00:00Z",
    "due_local": "2026-12-12T18:00:00-03:00",
    "completed": true,
    "completed_at": "2026-12-11T12:05:00Z",
    "notes": "Valor: R$ 180,00",
    "priority": 5,
    "revision": "\"etag-new3\""
  },
  "meta": {"already_completed": false},
  "request_id": "req_01J9Z8K9"
}
```

Repetir devolve `200` com `already_completed: true` e a mesma data. Erro principal: `404 LEMBRETE_NAO_ENCONTRADO`; corpo não vazio, `400 VALIDACAO_FALHOU`; `Content-Type` diferente de JSON, `415 TIPO_CONTEUDO_INVALIDO`.

### 4.9 GET /v1/audit

Parâmetros: `from`/`to` (ISO 8601, padrão últimas 24h, máximo 90 dias; `from` inclusivo, `to` exclusivo), `agent`, `action`, `limit` (padrão 50, máximo 100), `cursor`.

Ações: `event.create`, `event.update`, `event.delete`, `reminder.create`, `reminder.complete`.

```http
GET /v1/audit?from=2026-12-01T00:00:00Z&to=2026-12-12T00:00:00Z&agent=resumo-diario&limit=50 HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200`:

```json
{
  "ok": true,
  "data": {
    "items": [
      {
        "id": 1842,
        "at": "2026-12-11T12:00:00Z",
        "agent": "resumo-diario",
        "action": "event.create",
        "target": {"type": "event", "id": "evt_4b1c9e0a7d2f6c3581a0e4b7", "alias": "pessoal", "uid": "3F2504E0-4F89-11D3-9A0C-0305E82C3301", "calendar_id": "cal_7f3a91c2b4de"},
        "result": "success",
        "request_id": "req_01J9Z8K3",
        "summary_before": null,
        "summary_after": {"title": "Reunião de arquitetura", "start": "2026-12-15T17:00:00Z", "end": "2026-12-15T18:00:00Z"}
      }
    ],
    "has_more": false,
    "next_cursor": null
  },
  "request_id": "req_01J9Z8KA"
}
```

`result`: `success`, `failed` ou `unknown` (processo caiu no meio); `pending` não é resultado de API. O cursor é opaco (`base64url` de `v1|audit_id|fingerprint`) e ordena por `audit_id DESC`; o `fingerprint` cobre `from,to,agent,action`, e cursor com filtro diferente retorna `400 REQUISICAO_INVALIDA`. Com filtro fixo, `audit_id < cursor` não repete nem pula; linha nova tem id maior e fica fora das páginas seguintes. O purge pode remover linha antes de ela aparecer; é a única perda por desenho.

Erros principais: `400 JANELA_EXCEDIDA`, `400 REQUISICAO_INVALIDA` para cursor/filtro inválido, `503 BANCO_INDISPONIVEL`.

### 4.10 PATCH /v1/events/{id} (v1.1)

Cabeçalhos: `If-Match: <revision>` **obrigatório**; sem ele, `428 PRECONDICAO_NECESSARIA`; ETag vencido, `412 PRECONDICAO_FALHOU`.
Parâmetro de query: `scope=occurrence|series` conforme a tabela abaixo.

| Situação | `scope` | Efeito |
|---|---|---|
| Evento não recorrente | omitido | Atualiza o evento |
| Série inteira | `series` + id do mestre | Atualiza o mestre, preserva overrides |
| Uma ocorrência | `occurrence` + id da ocorrência | Cria/atualiza override com `RECURRENCE-ID` |
| Recorrente sem `scope` | — | `409 ESCOPO_OCORRENCIA_OBRIGATORIO` |
| `series` com id de ocorrência, ou `occurrence` com id de mestre | — | `400 VALIDACAO_FALHOU` |

Corpo (só campos enviados; `recurrence: null` remove a série, mas série com overrides retorna `409 EDICAO_BLOQUEADA`):

```json
{"title": "Reunião de arquitetura (nova sala)", "location": "Sala 4"}
```

Requisição completa: `PATCH /v1/events/evt_4b1c..._20261215T170000Z?scope=occurrence`.

Resposta `200` com o evento completo (mesmo schema de 4.3):

```json
{
  "ok": true,
  "data": {
    "id": "evt_4b1c9e0a7d2f6c3581a0e4b7_20261215T170000Z",
    "uid": "3F2504E0-4F89-11D3-9A0C-0305E82C3301",
    "calendar_id": "cal_7f3a91c2b4de",
    "title": "Reunião de arquitetura (nova sala)",
    "start": "2026-12-15T17:00:00Z",
    "end": "2026-12-15T18:00:00Z",
    "start_local": "2026-12-15T14:00:00-03:00",
    "end_local": "2026-12-15T15:00:00-03:00",
    "timezone": "America/Sao_Paulo",
    "all_day": false,
    "location": "Sala 4",
    "notes": "Levar o contrato da API.",
    "status": "confirmed",
    "recurrence": {"rule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4", "series_id": "evt_4b1c9e0a7d2f6c3581a0e4b7", "occurrence_id": "2026-12-15T17:00:00Z"},
    "revision": "\"etag-new4\"",
    "updated_at": "2026-12-11T12:10:00Z"
  },
  "request_id": "req_01J9Z8KE"
}
```

Erros principais: `400 VALIDACAO_FALHOU` (UID/calendário imutável, `scope` incompatível), `409 ESCOPO_OCORRENCIA_OBRIGATORIO`, `409 EDICAO_BLOQUEADA` (convidados/anexo, propriedade não preservável, série com overrides), `412`, `428`, `422` de fuso/RRULE, `503 CONFIRMACAO_PENDENTE` se o PUT pode ter sido aplicado.

### 4.11 DELETE /v1/events/{id} (v1.1)

Cabeçalhos: `If-Match: <revision>` **obrigatório**; sem ele, `428 PRECONDICAO_NECESSARIA`; ETag vencido, `412 PRECONDICAO_FALHOU`.
Corpo: `{"confirm_uid": "<UID do alvo>"}`; ausente ou diferente do UID do alvo, `400 CONFIRMACAO_OBRIGATORIA`.
Parâmetro: `scope=occurrence|series` para recorrente; sem ele, `409 ESCOPO_OCORRENCIA_OBRIGATORIO`.

```http
DELETE /v1/events/evt_4b1c9e0a7d2f6c3581a0e4b7_20261215T170000Z?scope=occurrence HTTP/1.1
Authorization: Bearer <token>
Content-Type: application/json
If-Match: "etag-abc123"

{"confirm_uid": "3F2504E0-4F89-11D3-9A0C-0305E82C3301"}
```

Resposta `200` com o evento removido completo e os overrides removidos:

```json
{
  "ok": true,
  "data": {
    "deleted": {
      "id": "evt_4b1c9e0a7d2f6c3581a0e4b7_20261215T170000Z",
      "uid": "3F2504E0-4F89-11D3-9A0C-0305E82C3301",
      "calendar_id": "cal_7f3a91c2b4de",
      "title": "Reunião de arquitetura",
      "start": "2026-12-15T17:00:00Z",
      "end": "2026-12-15T18:00:00Z",
      "start_local": "2026-12-15T14:00:00-03:00",
      "end_local": "2026-12-15T15:00:00-03:00",
      "timezone": "America/Sao_Paulo",
      "all_day": false,
      "location": "Sala 2",
      "notes": "Levar o contrato da API.",
      "status": "confirmed",
      "recurrence": {"rule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4", "series_id": "evt_4b1c9e0a7d2f6c3581a0e4b7", "occurrence_id": "2026-12-15T17:00:00Z"},
      "revision": "\"etag-abc123\"",
      "updated_at": "2026-12-11T12:00:00Z"
    },
    "overrides": []
  },
  "request_id": "req_01J9Z8KB"
}
```

`scope=series` exige `confirm_uid` do mestre e apaga o mestre e todos os overrides; `scope=occurrence` apaga só a ocorrência. `scope=series` é a confirmação adicional da série: não há flag extra. Evento com `ATTENDEE`, `ORGANIZER` ou `ATTACH` retorna `409 EDICAO_BLOQUEADA` e não é apagado. Um evento por chamada; não existe rota de lote (`405`). O log guarda o conteúdo de todos os removidos.

Erros principais: `400 CONFIRMACAO_OBRIGATORIA`, `404 EVENTO_NAO_ENCONTRADO`, `409 ESCOPO_OCORRENCIA_OBRIGATORIO`/`409 EDICAO_BLOQUEADA`, `412`, `428`, `503 CONFIRMACAO_PENDENTE` se o DELETE pode ter sido aplicado.

### 4.12 Idempotência

`Idempotency-Key` tem 8 a 128 caracteres e vale 24h. A chave é única por `(chave, token_id, rota)`; o corpo canônico é o JSON sem chave duplicada, com chaves ordenadas, separadores `,`/`:` e UTF-8, resumido em SHA-256. O replay devolve a resposta original: 2xx volta como sucesso, 4xx/503 volta como o mesmo erro. O servidor nunca repete PUT/DELETE sozinho.

| Caso | Condição | Resposta | Banco |
|---|---|---|---|
| Replay | mesma chave/token/rota/corpo, `status` 2xx | original + `Idempotent-Replay: true` | não altera |
| Em voo | mesma chave/corpo, `status NULL`, ≤5 min | `409 IDEMPOTENCIA_EM_VOO` | não altera |
| Conflito | corpo diferente na mesma rota | `409 IDEMPOTENCIA_CONFLITANTE` | não altera |
| Terminal | mesma chave/corpo, `status` 4xx ou 503 | replay do 4xx/503 | não altera |
| Antes do envio | DNS/TLS/conexão antes do PUT | `503 APPLE_INDISPONIVEL` | apaga a linha; chave livre |
| Órfão | `status NULL`, >5 min no boot | `503 CONFIRMACAO_PENDENTE` | `status=503` + resposta; audit `unknown` |

`CONFIRMACAO_PENDENTE` é terminal para a chave: repetir com ela devolve o mesmo 503. O agente consulta `details.id`/`details.uid`; se o evento existir com esse id/uid, encerra; se a ausência for confirmada, repete com chave nova. Sem confirmação, não repete.

### 4.13 Apple: o que vira 503

`APPLE_INDISPONIVEL` só é usado quando é certo que nada foi escrito. `CONFIRMACAO_PENDENTE` é usado quando o PUT/DELETE pode ter sido aplicado; devolve `uid` e `id` quando conhecido e manda consultar antes de repetir.

| Falha | Retry | Resposta |
|---|---|---|
| DNS/TLS/conexão, ou 400/outro 4xx antes do envio | 0 | `503 APPLE_INDISPONIVEL`; chave livre |
| GET/REPORT timeout ou 5xx | 2 | `503 APPLE_INDISPONIVEL`; nada escrito |
| PUT/DELETE timeout ou 5xx | 0 | `503 CONFIRMACAO_PENDENTE`; chave 503; audit `unknown` |
| 401/403 | 0 | `503 CREDENCIAL_APPLE_INVALIDA`; chave livre |
| 412 | 0 | `412 PRECONDICAO_FALHOU`; chave terminal |
| 404 | 0 | `404 EVENTO_NAO_ENCONTRADO`/`404 CALENDARIO_NAO_ENCONTRADO`; chave terminal |
| 429, circuito aberto ou fila cheia | 0 | `503 APPLE_INDISPONIVEL`/`503 SERVICO_SOBRECARGA` + `Retry-After` |

## 5. Catálogo de erros

São **32 códigos de negócio + 4 de transporte = 36**. `CONFLITO_VERSAO` foi removido; ETag vencido agora é `412 PRECONDICAO_FALHOU`. `ETAG_DESATUALIZADO` não é código de API: era alias interno e não deve ser emitido.

| Código | HTTP | Mensagem pt-BR | Quando |
|---|---|---|---|
| `REQUISICAO_INVALIDA` | 400 | A requisição não pôde ser lida. Verifique o JSON e os parâmetros. | JSON malformado, query/cursor inválido |
| `PARAMETROS_OBRIGATORIOS` | 400 | Informe os campos obrigatórios: {campos}. | Falta campo/parâmetro |
| `JANELA_EXCEDIDA` | 400 | O período máximo por consulta é de 90 dias. | `from`/`to` acima do limite |
| `CONFIRMACAO_OBRIGATORIA` | 400 | Para apagar, envie confirm_uid com o UID do evento. A exclusão é definitiva. | DELETE sem confirmação ou com UID diferente |
| `IDEMPOTENCY_KEY_AUSENTE` | 400 | Envie o header Idempotency-Key para criar com segurança. | POST de criação sem chave |
| `VALIDACAO_FALHOU` | 400 | Um ou mais campos são inválidos. | Título vazio, fim antes do início, prioridade fora de 0-9, UID/calendário alterado |
| `TOKEN_AUSENTE` | 401 | Token de acesso ausente. | Sem `Authorization` |
| `TOKEN_INVALIDO` | 401 | Token de acesso inválido ou revogado. | Token desconhecido/expirado |
| `ESCOPO_INSUFICIENTE` | 403 | Este token não tem o escopo necessário para a operação. | Ação/alias fora do escopo |
| `ROTA_NAO_ENCONTRADA` | 404 | Rota não encontrada. | Caminho inexistente |
| `EVENTO_NAO_ENCONTRADO` | 404 | Evento não encontrado. | Id ausente ou removido |
| `LEMBRETE_NAO_ENCONTRADO` | 404 | Lembrete não encontrado. | Id ausente ou removido |
| `CALENDARIO_NAO_ENCONTRADO` | 404 | Calendário ou lista não encontrado. | `calendar_id`/`list_id` inválido |
| `ESCOPO_OCORRENCIA_OBRIGATORIO` | 409 | Este evento é recorrente. Informe scope=occurrence ou scope=series. | Série sem escolha |
| `IDEMPOTENCIA_CONFLITANTE` | 409 | A mesma Idempotency-Key foi usada com um corpo diferente. | Reuso indevido de chave |
| `IDEMPOTENCIA_EM_VOO` | 409 | A mesma Idempotency-Key já está em processamento. Aguarde a primeira terminar. | Concorrência com a mesma chave |
| `EDICAO_BLOQUEADA` | 409 | Este evento não pode ser alterado com segurança: {motivo}. | Convidados/anexo, propriedade não preservável, série com overrides |
| `PRECONDICAO_FALHOU` | 412 | O recurso mudou ou o identificador já existe; leia de novo. | ETag vencido ou UID existente |
| `PAYLOAD_EXCEDIDO` | 413 | O corpo da requisição passa de 64 KB. | Corpo grande |
| `TIPO_CONTEUDO_INVALIDO` | 415 | Envie Content-Type: application/json. | Content-Type ausente ou diferente |
| `FUSO_INVALIDO` | 422 | Fuso inválido. Use um nome IANA, como America/Sao_Paulo. | `tz`/`TZID` desconhecido |
| `RRULE_NAO_SUPORTADA` | 422 | A regra de recorrência usa um recurso não suportado nesta versão. | Fora do subconjunto do ADR-004 |
| `RECORRENCIA_NAO_SUPORTADA` | 422 | Esta forma de recorrência não é suportada nesta versão. | `RDATE`, `RECURRENCE-ID;RANGE=THISANDFUTURE` |
| `RESULTADO_MUITO_GRANDE` | 422 | A consulta gera mais de 1.000 ocorrências ou passa de 1 MiB. Reduza o período ou o limit. | Expansão/resposta acima do teto |
| `PRECONDICAO_NECESSARIA` | 428 | Envie If-Match com a revision lida. | PATCH/DELETE sem `If-Match` |
| `LIMITE_REQUISICOES` | 429 | Muitas requisições em pouco tempo. Aguarde e tente de novo. | Rate limit por token |
| `ERRO_INTERNO` | 500 | Erro interno. Tente de novo e informe o request_id se persistir. | Falha inesperada |
| `APPLE_INDISPONIVEL` | 503 | O calendário da Apple está indisponível; nada foi alterado. | GET/REPORT, ou falha antes do PUT |
| `CREDENCIAL_APPLE_INVALIDA` | 503 | A credencial da Apple foi recusada. O operador precisa atualizar a senha de app. | 401/403 da Apple |
| `BANCO_INDISPONIVEL` | 503 | O banco local está indisponível. Tente de novo. | SQLite travado/fechado |
| `CONFIRMACAO_PENDENTE` | 503 | A escrita pode ter sido aplicada. Consulte o id ou o uid antes de repetir. | PUT/DELETE timeout/5xx, ou leitura de volta falhou |
| `SERVICO_SOBRECARGA` | 503 | Serviço sobrecarregado; tente em alguns segundos. | Fila da Apple cheia/circuito aberto |

Transporte, antes do handler:

| Código | HTTP | Quando |
|---|---|---|
| `ORIGEM_PROIBIDA` | 403 | Requisição com qualquer `Origin` presente |
| `METODO_NAO_PERMITIDO` | 405 | Método não previsto para a rota; `Allow` quando fizer sentido |
| `HOST_INVALIDO` | 421 | `Host` diferente de `127.0.0.1:<porta>` ou `localhost:<porta>` |
| `CABECALHOS_EXCEDIDOS` | 431 | Mais de 8 KiB ou 50 cabeçalhos |

`429` inclui `Retry-After` em segundos e `X-RateLimit-Remaining`. `503` de escrita garante que o servidor **não** repetiu a operação sozinho.

## 6. Paginação e limites

| Item | Limite |
|---|---|
| Janela de eventos | 90 dias inclusivos por chamada; acima: `400 JANELA_EXCEDIDA` |
| Ocorrências por resposta | 1.000; acima: `422 RESULTADO_MUITO_GRANDE` (nunca trunca) |
| Resposta | 1 MiB; acima: `422 RESULTADO_MUITO_GRANDE` (o cliente reduz a janela; 500 seria falha do servidor) |
| Calendários por resposta | Todos os permitidos (volume atual: 5) |
| Lembretes por resposta | `limit` padrão 100, máximo 500 (volume do aceite, `01-spec.md` §5); `meta.total/has_more` |
| Auditoria | `limit` padrão 50, máximo 100; cursor opaco por `audit_id`; janela máxima 90 dias |
| Corpo da requisição | 64 KB; acima: `413 PAYLOAD_EXCEDIDO` |
| Cabeçalhos | 8 KiB no total e 50 campos; acima: `431 CABECALHOS_EXCEDIDOS` |
| URL e query | 2 KiB; acima: `400 REQUISICAO_INVALIDA` |
| `title` | 1 a 255 caracteres, sem CR/LF/controle |
| `location` | até 255 caracteres |
| `notes` | até 8.000 caracteres |
| `recurrence.rule` | até 512 caracteres |
| Datas | ano 1970-2100; duração máxima de 366 dias |
| Rate limit | 120 leituras/min e 30 escritas/min por token; burst 20/5; exclusão 10/min; consulta >30 dias 6/min; audit 10/min; saúde 30/min (detalhe em `02 §7.2`) |
| Timeout do cliente | 35s para escrita; 25s para leitura (cobre sync de 20s + margem) |
| Host/Origin/método | `Host` exato (421); qualquer `Origin` (403); allowlist de método (405) |
| `Content-Type` | `application/json` nas escritas; outro tipo: `415 TIPO_CONTEUDO_INVALIDO` |
