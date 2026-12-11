# 04 - Contrato da API v1

Base: `01-spec.md` e `03-arquitetura.md`. Contrato fechado para implementação. Rotas marcadas **v1.1** não entram na primeira entrega.

## 1. Convenções

| Item | Regra |
|---|---|
| Base URL | `http://127.0.0.1:8787` |
| Versão | Prefixo `/v1`; header `X-API-Version: 1` |
| Auth | `Authorization: Bearer <token>` em todas as rotas |
| Corpo | JSON UTF-8, `Content-Type: application/json`; máximo 64 KB |
| Datas | ISO 8601 com offset ou `Z`; dia inteiro em `YYYY-MM-DD` |
| Fuso padrão | `America/Sao_Paulo` quando `tz` não é enviado |
| IDs | Opacos e estáveis (`cal_`, `evt_`, `rem_`); não parsear fora do servidor |
| Escrita | `Idempotency-Key` obrigatório nos POST de criação |
| Rastreio | `X-Request-Id` opcional do cliente; servidor gera e devolve `request_id` |
| Sucesso | `{"ok": true, "data": ..., "meta": ..., "request_id": "..."}` |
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

## 2. Escopos

Formato: `<recurso>:<alias>:<ação>` (fonte: `02-seguranca.md` §3.2).

| Parte | Valores |
|---|---|
| Recurso | `events`, `reminders` |
| Alias | `pessoal`, `trabalho`, `faculdade`, `estudos`, `lembretes` |
| Ação | `read`, `create`, `update`, `delete` |

Escopo separado: `audit:read`, só para token de operador.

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
porque apagar exige ETag). Ação sem escopo, ou alias fora do escopo, recebe 403;
alias inexistente recebe 404. Nome do agente na auditoria vem do token, nunca do corpo.

## 3. Rotas

| Versão | Método | Caminho | Escopo | Entrada | Saída | Erros principais |
|---|---|---|---|---|---|---|
| v1 | GET | `/v1/health` | read | — | status, versão, checks | 401, 403, 503 |
| v1 | GET | `/v1/calendars` | read | — | calendários e listas | 401, 403, 503 |
| v1 | GET | `/v1/events` | read | `from`, `to`, `tz`, `calendar_id` | ocorrências expandidas | 400, 401, 403, 404, 422, 503 |
| v1 | GET | `/v1/events/{id}` | read | `tz` | evento ou ocorrência | 401, 403, 404, 422, 503 |
| v1 | POST | `/v1/events` | write | JSON + `Idempotency-Key` | evento criado | 400, 401, 403, 404, 409, 422, 503 |
| v1 | GET | `/v1/reminders` | read | `list_id`, `tz`, `limit` | lembretes pendentes | 400, 401, 403, 404, 422, 503 |
| v1 | POST | `/v1/reminders` | write | JSON + `Idempotency-Key` | lembrete criado | 400, 401, 403, 404, 422, 503 |
| v1 | POST | `/v1/reminders/{id}/complete` | write | `{}` | lembrete concluído | 401, 403, 404, 503 |
| v1 | GET | `/v1/audit` | read | `from`, `to`, `agent`, `action`, `limit`, `cursor` | registros | 400, 401, 403, 503 |
| v1.1 | PATCH | `/v1/events/{id}` | write | campos parciais, `scope` | evento atualizado | 400, 401, 403, 404, 409, 422, 503 |
| v1.1 | DELETE | `/v1/events/{id}` | delete | `confirm=true`, `scope` | evento removido | 400, 401, 403, 404, 409, 503 |

Além dos erros da tabela, qualquer rota pode devolver `429 LIMITE_REQUISICOES` (com `Retry-After`) e `500 ERRO_INTERNO`. Leitura que depende da Apple pode devolver `503 APPLE_INDISPONIVEL` ou `503 CREDENCIAL_APPLE_INVALIDA`.

## 4. Detalhe por rota

### 4.1 GET /v1/health

Requisição:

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

Requisição:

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

Erro principal: `503 APPLE_INDISPONIVEL` (sem lista parcial).

### 4.3 GET /v1/events

Parâmetros:

| Nome | Obrigatório | Regra |
|---|---|---|
| `from` | sim | `YYYY-MM-DD`, inclusivo, no fuso `tz` |
| `to` | sim | `YYYY-MM-DD`, inclusivo; `to - from + 1 <= 90` dias |
| `tz` | não | IANA; padrão `America/Sao_Paulo` |
| `calendar_id` | não | filtra um calendário de eventos |

Requisição:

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
- `422 RESULTADO_MUITO_GRANDE` acima de 1.000 ocorrências.
- `503 APPLE_INDISPONIVEL`.

### 4.4 GET /v1/events/{id}

`id` aceita evento único, mestre de série ou ocorrência (`evt_..._20261215T170000Z`). Parâmetro `tz` opcional.

Requisição:

```http
GET /v1/events/evt_9a02f1c7d8e34b605a1c2d3e?tz=America/Sao_Paulo HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200` (objeto completo como em 4.3; exemplo reduzido):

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

Cabeçalhos: `Idempotency-Key: <uuid>` obrigatório.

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

Resposta `201` com header `Location: /v1/events/{id}` e o evento confirmado por leitura de volta:

```json
{
  "ok": true,
  "data": {
    "id": "evt_4b1c9e0a7d2f6c3581a0e4b7",
    "calendar_id": "cal_7f3a91c2b4de",
    "title": "Reunião de arquitetura",
    "start": "2026-12-15T17:00:00Z",
    "end": "2026-12-15T18:00:00Z",
    "all_day": false,
    "recurrence": {"rule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4", "series_id": "evt_4b1c9e0a7d2f6c3581a0e4b7", "occurrence_id": null},
    "revision": "\"etag-new1\""
  },
  "request_id": "req_01J9Z8KC"
}
```

Erro principal: `409 IDEMPOTENCIA_CONFLITANTE` quando a chave repete com corpo diferente. `400 VALIDACAO_FALHOU` para título vazio ou `end` antes de `start`. `404 CALENDARIO_NAO_ENCONTRADO` para `calendar_id` inválido. `503 CONFIRMACAO_PENDENTE` quando a Apple aceitou o PUT mas a leitura de volta falhou; `details.id` permite conferir sem repetir.

### 4.6 GET /v1/reminders

Parâmetros: `list_id` (opcional), `tz` (opcional), `limit` (padrão 100, máximo 200). Só pendentes.

Requisição:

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
  "request_id": "req_01J9Z8K8"
}
```

Sem vencimento: `"due": null, "due_local": null`, ordenado ao fim. Erros principais: `404 CALENDARIO_NAO_ENCONTRADO` para `list_id` inválido, `422 FUSO_INVALIDO` e `503 APPLE_INDISPONIVEL`.

### 4.7 POST /v1/reminders

Cabeçalhos: `Idempotency-Key: <uuid>` obrigatório.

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

Resposta `201` com `Location: /v1/reminders/{id}` e o lembrete confirmado:

```json
{
  "ok": true,
  "data": {
    "id": "rem_6d1f0a9c3b7e5284a1c0d9f2",
    "list_id": "cal_2c8d40e6a1b9",
    "title": "Pagar conta de luz",
    "due": "2026-12-12T21:00:00Z",
    "completed": false,
    "revision": "\"etag-new2\""
  },
  "request_id": "req_01J9Z8KD"
}
```

`list_id` pode ser omitido se existir exatamente uma lista de lembretes; com zero ou mais de uma, `400 PARAMETROS_OBRIGATORIOS`.

Erro principal: `400 VALIDACAO_FALHOU` sem título; `404 CALENDARIO_NAO_ENCONTRADO` para `list_id` inválido; `422 FUSO_INVALIDO` em `due` sem offset válido.

### 4.8 POST /v1/reminders/{id}/complete

Requisição:

```http
POST /v1/reminders/rem_6d1f0a9c3b7e5284a1c0d9f2/complete HTTP/1.1
Authorization: Bearer <token>
Content-Type: application/json

{}
```

Corpo vazio `{}`. Idempotente por natureza.

Resposta `200`:

```json
{
  "ok": true,
  "data": {
    "id": "rem_6d1f0a9c3b7e5284a1c0d9f2",
    "completed": true,
    "completed_at": "2026-12-11T12:05:00Z"
  },
  "meta": {"already_completed": false},
  "request_id": "req_01J9Z8K9"
}
```

Repetir devolve `200` com `already_completed: true` e a mesma data. Erro principal: `404 LEMBRETE_NAO_ENCONTRADO`.

### 4.9 GET /v1/audit

Parâmetros: `from`/`to` (ISO 8601, padrão últimas 24h, máximo 90 dias), `agent`, `action`, `limit` (padrão 50, máximo 200), `cursor`.

Ações: `event.create`, `event.update`, `event.delete`, `reminder.create`, `reminder.complete`.

Requisição:

```http
GET /v1/audit?from=2026-12-01T00:00:00Z&to=2026-12-11T23:59:59Z&agent=resumo-diario&limit=50 HTTP/1.1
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
        "target": {"type": "event", "id": "evt_4b1c9e0a7d2f6c3581a0e4b7", "calendar_id": "cal_7f3a91c2b4de"},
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

`result`: `success`, `failed` ou `unknown` (processo caiu no meio). Erro principal: `400 JANELA_EXCEDIDA`.

### 4.10 PATCH /v1/events/{id} (v1.1)

Cabeçalhos: `If-Match: <revision>` opcional; se enviado e vencido, `409 CONFLITO_VERSAO`.
Parâmetro de query: `scope=occurrence|series` conforme a tabela abaixo.

Regra de série:

| Situação | `scope` | Efeito |
|---|---|---|
| Evento não recorrente | omitido | Atualiza o evento |
| Série inteira | `series` + id do mestre | Atualiza o mestre, preserva overrides |
| Uma ocorrência | `occurrence` + id da ocorrência | Cria/atualiza override com `RECURRENCE-ID` |
| Recorrente sem `scope` | — | `409 ESCOPO_OCORRENCIA_OBRIGATORIO` |

Corpo (só campos enviados; `recurrence: null` remove a série):

```json
{"title": "Reunião de arquitetura (nova sala)", "location": "Sala 4"}
```

Requisição completa: `PATCH /v1/events/evt_4b1c..._20261215T170000Z?scope=occurrence`.

Resposta `200` com o evento atualizado:

```json
{
  "ok": true,
  "data": {
    "id": "evt_4b1c9e0a7d2f6c3581a0e4b7_20261215T170000Z",
    "title": "Reunião de arquitetura (nova sala)",
    "location": "Sala 4",
    "start": "2026-12-15T17:00:00Z",
    "end": "2026-12-15T18:00:00Z",
    "revision": "\"etag-new3\"",
    "updated_at": "2026-12-11T12:10:00Z"
  },
  "request_id": "req_01J9Z8KE"
}
```

Erro principal: `409 ESCOPO_OCORRENCIA_OBRIGATORIO`; a escrita não acontece.

### 4.11 DELETE /v1/events/{id} (v1.1)

Parâmetros: `confirm=true` obrigatório; `scope=occurrence|series` para recorrente.

```http
DELETE /v1/events/evt_4b1c9e0a7d2f6c3581a0e4b7_20261215T170000Z?confirm=true&scope=occurrence HTTP/1.1
Authorization: Bearer <token>
```

Resposta `200`:

```json
{
  "ok": true,
  "data": {"deleted": {"id": "evt_4b1c9e0a7d2f6c3581a0e4b7_20261215T170000Z", "title": "Reunião de arquitetura", "start": "2026-12-15T17:00:00Z", "end": "2026-12-15T18:00:00Z"}},
  "request_id": "req_01J9Z8KB"
}
```

Erro principal: `400 CONFIRMACAO_OBRIGATORIA` sem `confirm=true` (nada é apagado). Série com overrides apaga mestre e overrides; o log guarda o conteúdo de todos.

## 5. Catálogo de erros

| Código | HTTP | Mensagem pt-BR | Quando |
|---|---|---|---|
| `REQUISICAO_INVALIDA` | 400 | A requisição não pôde ser lida. Verifique o JSON e os parâmetros. | JSON malformado, query inválida |
| `PARAMETROS_OBRIGATORIOS` | 400 | Informe os campos obrigatórios: {campos}. | Falta campo/parâmetro |
| `JANELA_EXCEDIDA` | 400 | O período máximo por consulta é de 90 dias. | `from`/`to` acima do limite |
| `CONFIRMACAO_OBRIGATORIA` | 400 | Para apagar, envie confirm=true. A exclusão é definitiva. | DELETE sem confirmação |
| `IDEMPOTENCY_KEY_AUSENTE` | 400 | Envie o header Idempotency-Key para criar com segurança. | POST de criação sem chave |
| `VALIDACAO_FALHOU` | 400 | Um ou mais campos são inválidos. | Título vazio, fim antes do início, prioridade fora de 0-9 |
| `TOKEN_AUSENTE` | 401 | Token de acesso ausente. | Sem `Authorization` |
| `TOKEN_INVALIDO` | 401 | Token de acesso inválido ou revogado. | Token desconhecido/expirado |
| `ESCOPO_INSUFICIENTE` | 403 | Este token não tem o escopo necessário para a operação. | Ex.: read tentando escrever |
| `ROTA_NAO_ENCONTRADA` | 404 | Rota não encontrada. | Caminho inexistente |
| `EVENTO_NAO_ENCONTRADO` | 404 | Evento não encontrado. | Id ausente ou removido |
| `LEMBRETE_NAO_ENCONTRADO` | 404 | Lembrete não encontrado. | Id ausente ou removido |
| `CALENDARIO_NAO_ENCONTRADO` | 404 | Calendário ou lista não encontrado. | `calendar_id`/`list_id` inválido |
| `ESCOPO_OCORRENCIA_OBRIGATORIO` | 409 | Este evento é recorrente. Informe scope=occurrence ou scope=series. | Série sem escolha |
| `CONFLITO_VERSAO` | 409 | O evento mudou desde a sua leitura. Leia de novo e reenvie. | `If-Match` vencido |
| `IDEMPOTENCIA_CONFLITANTE` | 409 | A mesma Idempotency-Key foi usada com um corpo diferente. | Reuso indevido de chave |
| `IDEMPOTENCIA_EM_VOO` | 409 | A mesma Idempotency-Key já está em processamento. Aguarde a primeira terminar. | Concorrência com a mesma chave |
| `PAYLOAD_EXCEDIDO` | 413 | O corpo da requisição passa de 64 KB. | Corpo grande |
| `FUSO_INVALIDO` | 422 | Fuso inválido. Use um nome IANA, como America/Sao_Paulo. | `tz`/`TZID` desconhecido |
| `RRULE_NAO_SUPORTADA` | 422 | A regra de recorrência usa um recurso não suportado nesta versão. | Fora do subconjunto do ADR-004 |
| `RECORRENCIA_NAO_SUPORTADA` | 422 | Esta forma de recorrência não é suportada nesta versão. | `RDATE`, `RECURRENCE-ID;RANGE=THISANDFUTURE` |
| `RESULTADO_MUITO_GRANDE` | 422 | A consulta gera mais de 1.000 ocorrências. Reduza o período. | Expansão acima do teto |
| `LIMITE_REQUISICOES` | 429 | Muitas requisições em pouco tempo. Aguarde e tente de novo. | Rate limit por token |
| `ERRO_INTERNO` | 500 | Erro interno. Tente de novo e informe o request_id se persistir. | Falha inesperada |
| `APPLE_INDISPONIVEL` | 503 | O calendário da Apple está indisponível no momento. Nada foi alterado. | Timeout, 5xx ou 4xx da Apple |
| `CREDENCIAL_APPLE_INVALIDA` | 503 | A credencial da Apple foi recusada. O operador precisa atualizar a senha de app. | 401/403 da Apple |
| `BANCO_INDISPONIVEL` | 503 | O banco local está indisponível. Tente de novo. | SQLite travado/fechado |
| `CONFIRMACAO_PENDENTE` | 503 | A escrita foi enviada, mas a leitura de confirmação falhou. Consulte o id antes de repetir. | PUT aceito, GET de volta falhou |

`429` inclui `Retry-After` em segundos e `X-RateLimit-Remaining`. `503` de escrita garante que o servidor **não** repetiu a operação sozinho.

São 28 códigos de negócio. Além deles, o servidor pode recusar uma requisição
antes de chegar ao handler, com três códigos de transporte que também usam o
envelope:

| Código | HTTP | Quando |
|---|---|---|
| `HOST_INVALIDO` | 421 | Cabeçalho `Host` diferente de `127.0.0.1:<porta>` ou `localhost:<porta>` |
| `ORIGEM_PROIBIDA` | 403 | Requisição com qualquer `Origin` presente |
| `METODO_NAO_PERMITIDO` | 405 | Método não previsto para a rota |

## 6. Paginação e limites

| Item | Limite |
|---|---|
| Janela de eventos | 90 dias inclusivos por chamada; acima: `400 JANELA_EXCEDIDA` |
| Ocorrências por resposta | 1.000; acima: `422 RESULTADO_MUITO_GRANDE` (nunca trunca) |
| Calendários por resposta | Todos (volume atual: 5) |
| Lembretes por resposta | `limit` padrão 100, máximo 200 |
| Auditoria | `limit` padrão 50, máximo 200; cursor opaco; janela máxima 90 dias |
| Corpo da requisição | 64 KB |
| `title` | 1 a 255 caracteres |
| `location` | até 255 caracteres |
| `notes` | até 4.000 caracteres |
| `recurrence.rule` | até 512 caracteres |
| Rate limit | 60 leituras/min e 20 escritas/min por token; burst 10 |
| Timeout do cliente | 30s para escrita; 10s para leitura |

Paginação da auditoria: `cursor` é opaco (base64 de `timestamp|id`); `has_more=false` e `next_cursor=null` no fim. A ordem é do mais recente para o mais antigo. Eventos e lembretes não paginam na v1; o teto de ocorrências e o `limit` bastam no volume previsto.
