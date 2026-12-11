# 10 - Exemplos de consumo da API v1

Base: `04-contrato-api.md` congelado. Todo exemplo usa somente rota, campo, código e mensagem que o contrato define. Onde o `04` não define um campo, ele não aparece aqui.

Os `request_id` dos exemplos são ilustrativos: o servidor sempre gera um novo a cada requisição e ignora o `X-Request-Id` do cliente.

## 0. Resumo das rotas de leitura

| Rota | Escopo mínimo | Exemplo |
|---|---|---|
| `GET /v1/health` | qualquer token válido | §2.1 |
| `GET /v1/calendars` | ao menos um `read` | §2.2 |
| `GET /v1/events` | `events:<alias>:read` | §2.3 |
| `GET /v1/events/{id}` | `events:<alias>:read` | §2.4 |
| `GET /v1/reminders` | `reminders:<alias>:read` | §2.5 |
| `GET /v1/audit` | `audit:read` (token de operador) | §2.6 |

## 1. Token

### 1.1 Emitir

CLI local, rodando como o usuário do serviço, na raiz do projeto:

```bash
python -m agenda.cli.tokens emitir --agente resumo-diario --escopo events:pessoal:read
```

Para os exemplos de leitura abaixo, emita com os três escopos usados:

```bash
python -m agenda.cli.tokens emitir \
  --agente resumo-diario \
  --escopo events:pessoal:read \
  --escopo events:trabalho:read \
  --escopo reminders:lembretes:read
```

Saída (ilustrativa; o token aparece uma única vez):

```text
token_id: <uuid>
agente: resumo-diario
escopos: events:pessoal:read, events:trabalho:read, reminders:lembretes:read
expira_em: 2027-03-11T12:00:00Z

Token (exibido uma vez; guarde em arquivo com modo 600):
oaa_v1_<43 caracteres>
```

O token tem 50 caracteres: o prefixo `oaa_v1_` mais 43 caracteres aleatórios (`02 §3.1`). Não é possível recuperá-lo depois; se perder, revogue e emita outro.

Para a rota de auditoria, emita um token de operador separado:

```bash
python -m agenda.cli.tokens emitir --agente operador --operador --escopo audit:read
```

Não acrescente `audit:read` ao token do agente comum (`04 §2`).

O banco padrão é `data/agenda.db`. Se o serviço usa outro caminho, informe `--db` ou `AGENDA_DB_PATH`; o CLI não cria o banco, só lê as tabelas existentes.

### 1.2 Guardar em arquivo 600

Grave direto no arquivo, sem exibir o token na tela e sem colocá-lo em variável exportada:

```bash
set -o pipefail
umask 077
mkdir -p "$HOME/.config/apple-agenda"
chmod 700 "$HOME/.config/apple-agenda"

python -m agenda.cli.tokens emitir \
  --agente resumo-diario \
  --escopo events:pessoal:read \
  --escopo events:trabalho:read \
  --escopo reminders:lembretes:read \
  | tail -n 1 > "$HOME/.config/apple-agenda/token"

chmod 600 "$HOME/.config/apple-agenda/token"
```

Conferência (o token tem 50 caracteres; com o newline do `print`, 51 bytes):

```bash
wc -c < "$HOME/.config/apple-agenda/token"
```

Se o comando falhar, o arquivo fica vazio. Confira com `test -s` antes de usar. O `umask 077` garante a criação em `600`; o `chmod` cobre um arquivo que já existia.

### 1.3 Wrapper do `curl`

O token não deve aparecer no `argv` nem no histórico. Este wrapper lê o arquivo e entrega os cabeçalhos ao `curl` por `--config`, que lê da entrada padrão:

```bash
#!/usr/bin/env bash
# agenda-curl: lê o token do arquivo 600 e o envia sem literal em argv.
set -euo pipefail

TOKEN_FILE="${AGENDA_TOKEN_FILE:-$HOME/.config/apple-agenda/token}"
[ -r "$TOKEN_FILE" ] || { echo "token ilegível: $TOKEN_FILE" >&2; exit 1; }

token="$(tr -d '\n' < "$TOKEN_FILE")"
printf 'header = "Authorization: Bearer %s"\n' "$token" \
  | curl --config - --silent --show-error "$@"
```

Salve como `~/bin/agenda-curl`, `chmod 700`. Os exemplos abaixo usam `agenda-curl`.

Todo `agenda-curl` abaixo envia este cabeçalho, além dos que aparecem no comando:

| Cabeçalho | Valor |
|---|---|
| `Authorization` | `Bearer <token do arquivo 600>` |

O wrapper reserva o `stdin` para o `--config`. Envie corpo com `--data-binary @arquivo`, nunca com `--data @-`.

## 2. Leitura

### 2.1 `GET /v1/health`

Qualquer token válido; não exige escopo.

```bash
agenda-curl http://127.0.0.1:8787/v1/health
```

Resposta `200` (`04 §4.1`):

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

Degradado ainda é `200`, com `status: degraded` e `message` no check com erro. `checks` aceita `ok`, `error` e `unknown`; `unknown` só antes da primeira verificação ativa. O endpoint não chama a Apple; responde em menos de 1s com o resultado do último ciclo.

### 2.2 `GET /v1/calendars`

Exige ao menos um `events:<alias>:read` ou `reminders:<alias>:read`. Devolve só os aliases permitidos.

```bash
agenda-curl http://127.0.0.1:8787/v1/calendars
```

Resposta `200` (`04 §4.2`):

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

Token sem nenhum `read` recebe `403 ESCOPO_INSUFICIENTE`. Falha da Apple recebe `503 APPLE_INDISPONIVEL`, sem lista parcial.

### 2.3 `GET /v1/events`

Parâmetros: `from` e `to` obrigatórios (`YYYY-MM-DD`, inclusivos, no fuso `tz`), `tz` opcional (padrão `America/Sao_Paulo`) e `calendar_id` opcional.

```bash
agenda-curl --get http://127.0.0.1:8787/v1/events \
  --data-urlencode "from=2026-12-11" \
  --data-urlencode "to=2026-12-17" \
  --data-urlencode "tz=America/Sao_Paulo"
```

Resposta `200` (`04 §4.3`, trecho com duas ocorrências):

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

Limites e erros: janela de `to - from + 1 <= 90` dias (`400 JANELA_EXCEDIDA`); mais de 1.000 ocorrências ou 1 MiB (`422 RESULTADO_MUITO_GRANDE`, nunca trunca); `calendar_id` inexistente ou que não seja calendário de eventos (`404 CALENDARIO_NAO_ENCONTRADO`); `tz` inválido (`422 FUSO_INVALIDO`); RRULE fora do subconjunto (`422 RRULE_NAO_SUPORTADA`) ou `RDATE`/`RANGE=THISANDFUTURE` (`422 RECORRENCIA_NAO_SUPORTADA`).

### 2.4 `GET /v1/events/{id}`

O `id` aceita evento único, mestre de série ou ocorrência. `tz` é opcional.

```bash
agenda-curl --get "http://127.0.0.1:8787/v1/events/evt_9a02f1c7d8e34b605a1c2d3e" \
  --data-urlencode "tz=America/Sao_Paulo"
```

Resposta `200` (`04 §4.4`, exemplo reduzido; a resposta real traz o objeto completo de §4.3):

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

`id` ausente ou removido: `404 EVENTO_NAO_ENCONTRADO` (exemplo em §3.3).

### 2.5 `GET /v1/reminders`

Parâmetros: `list_id` opcional, `tz` opcional, `limit` com padrão 100 e máximo 500. Só pendentes.

```bash
agenda-curl --get http://127.0.0.1:8787/v1/reminders \
  --data-urlencode "tz=America/Sao_Paulo" \
  --data-urlencode "limit=100"
```

Resposta `200` (`04 §4.6`):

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

Lembrete sem vencimento vem com `due` e `due_local` nulos, ordenado ao fim. `meta.total` conta os pendentes; `meta.has_more` indica se há mais que o `limit`. `list_id` inválido: `404 CALENDARIO_NAO_ENCONTRADO`; `tz` inválido: `422 FUSO_INVALIDO`.

### 2.6 `GET /v1/audit`

Token de operador com `audit:read`. `from`/`to` são ISO 8601, `to` é exclusivo, a janela máxima é de 90 dias e `limit` vai até 100.

```bash
AGENDA_TOKEN_FILE="$HOME/.config/apple-agenda/token-operador" \
agenda-curl --get http://127.0.0.1:8787/v1/audit \
  --data-urlencode "from=2026-12-01T00:00:00Z" \
  --data-urlencode "to=2026-12-12T00:00:00Z" \
  --data-urlencode "agent=resumo-diario" \
  --data-urlencode "limit=50"
```

Resposta `200` (`04 §4.9`):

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

O cursor é opaco e ordena por `audit_id DESC`. Use `next_cursor` na próxima chamada com os mesmos filtros; cursor com filtro diferente retorna `400 REQUISICAO_INVALIDA`. `result` é `success`, `failed` ou `unknown`; `pending` não é resultado de API.

## 3. Erros

Todo erro usa o envelope `{"ok": false, "error": {"code", "message", "details"?}, "request_id"}`. `details` é opcional e, quando presente, segue a tabela do `04 §1.1`: objeto plano, chaves fixas por código, sem valor cru. Erro fora da tabela omite `details`.

### 3.1 `401 TOKEN_INVALIDO`

Token desconhecido, expirado ou revogado. O corpo não diferencia o motivo.

```bash
AGENDA_TOKEN_FILE=/tmp/token-revogado agenda-curl http://127.0.0.1:8787/v1/health
```

Resposta `401`:

```json
{
  "ok": false,
  "error": {
    "code": "TOKEN_INVALIDO",
    "message": "Token de acesso inválido ou revogado."
  },
  "request_id": "req_01J9Z8K3"
}
```

O que fazer: não repetir com o mesmo token. Confira se o arquivo está vazio, se o token venceu (90 dias por padrão) ou se foi revogado. Emita um novo e troque o arquivo. Sem `Authorization`, o código é `TOKEN_AUSENTE`, também `401`.

### 3.2 `403 ESCOPO_INSUFICIENTE`

Token válido, mas sem a ação ou o alias necessários. Exemplo: token só com `reminders:lembretes:read` tentando ler eventos.

```bash
AGENDA_TOKEN_FILE="$HOME/.config/apple-agenda/token-so-lembretes" \
agenda-curl --get http://127.0.0.1:8787/v1/events \
  --data-urlencode "from=2026-12-11" \
  --data-urlencode "to=2026-12-17"
```

Resposta `403`:

```json
{
  "ok": false,
  "error": {
    "code": "ESCOPO_INSUFICIENTE",
    "message": "Este token não tem o escopo necessário para a operação."
  },
  "request_id": "req_01J9Z8K4"
}
```

O que fazer: não repetir. Peça ao operador um token com `<recurso>:<alias>:<ação>` para o alias certo. Alias fora do escopo também é `403`; alias inexistente é `404`. Não use o token de outro agente: a auditoria perde a identidade.

### 3.3 `404 EVENTO_NAO_ENCONTRADO`

`id` ausente ou removido.

```bash
agenda-curl http://127.0.0.1:8787/v1/events/evt_naoexiste
```

Resposta `404` (`04 §4.4`):

```json
{
  "ok": false,
  "error": {
    "code": "EVENTO_NAO_ENCONTRADO",
    "message": "Evento não encontrado.",
    "details": {"id": "evt_naoexiste"}
  },
  "request_id": "req_01J9Z8K7B"
}
```

O que fazer: confira o `id` e procure na janela com `GET /v1/events`. Não repita um `POST` de criação só porque o `GET` deu `404`: isso pode duplicar o evento. Os `404` de `CALENDARIO_NAO_ENCONTRADO` e `LEMBRETE_NAO_ENCONTRADO` seguem a mesma regra.

### 3.4 `422 FUSO_INVALIDO`

`tz` ou `TZID` desconhecido. Exemplo com `America/Sao_Pauloo`.

```bash
agenda-curl --get http://127.0.0.1:8787/v1/events \
  --data-urlencode "from=2026-12-11" \
  --data-urlencode "to=2026-12-17" \
  --data-urlencode "tz=America/Sao_Pauloo"
```

Resposta `422`:

```json
{
  "ok": false,
  "error": {
    "code": "FUSO_INVALIDO",
    "message": "Fuso inválido. Use um nome IANA, como America/Sao_Paulo."
  },
  "request_id": "req_01J9Z8K5"
}
```

O que fazer: use um nome IANA válido. Sem `tz`, o padrão é `America/Sao_Paulo`. Não repita com o mesmo valor.

### 3.5 `429 LIMITE_REQUISICOES`

Limite por token. A resposta traz `Retry-After` em segundos e `X-RateLimit-Remaining`.

```http
HTTP/1.1 429 Too Many Requests
Content-Type: application/json; charset=utf-8
Retry-After: 12
X-RateLimit-Remaining: 0
X-Request-Id: req_01J9Z8K6
```

```json
{
  "ok": false,
  "error": {
    "code": "LIMITE_REQUISICOES",
    "message": "Muitas requisições em pouco tempo. Aguarde e tente de novo."
  },
  "request_id": "req_01J9Z8K6"
}
```

O que fazer: espere o `Retry-After` e use espera progressiva. Limites do contrato: 120 leituras/min, 30 escritas/min, 10 exclusões/min, 10 consultas de auditoria/min e 6/min para janela acima de 30 dias. Não troque de token para burlar o limite.

### 3.6 `503`

Exemplo de leitura com a Apple indisponível:

```bash
agenda-curl --get http://127.0.0.1:8787/v1/events \
  --data-urlencode "from=2026-12-11" \
  --data-urlencode "to=2026-12-17"
```

Resposta `503`:

```json
{
  "ok": false,
  "error": {
    "code": "APPLE_INDISPONIVEL",
    "message": "O calendário da Apple está indisponível; nada foi alterado."
  },
  "request_id": "req_01J9Z8K7"
}
```

O que fazer: leitura pode ser repetida com espera progressiva. `CREDENCIAL_APPLE_INVALIDA` exige ação do operador (atualizar a senha de app), não adianta repetir. `BANCO_INDISPONIVEL` pede nova tentativa. `SERVICO_SOBRECARGA` traz `Retry-After`. Em escrita, `CONFIRMACAO_PENDENTE` não se repete às cegas; veja §4.1.

## 4. Escrita (POST)

> **Nota:** as rotas de escrita ainda não existem em código. Estes exemplos são de contrato e serão conferidos na INI-33.

### 4.1 `POST /v1/events` - fluxo completo

Corpo (`evento.json`), igual ao `04 §4.5`:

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

Requisição:

```bash
agenda-curl -X POST http://127.0.0.1:8787/v1/events \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 5f0c2a7e-9d41-4b8a-b3c6-1e2d4f6a8b0c" \
  --data-binary @evento.json
```

`Idempotency-Key` é obrigatório, de 8 a 128 caracteres. Sem ele: `400 IDEMPOTENCY_KEY_AUSENTE`. A chave vale 24h e é única por `(chave, token_id, rota)`; o corpo canônico é o JSON sem chave duplicada, com chaves ordenadas, separadores `,`/`:` e UTF-8, resumido em SHA-256.

Resposta `201`, com `Location: /v1/events/evt_4b1c9e0a7d2f6c3581a0e4b7` (`04 §4.5`):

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

Guarde `data.id` e `data.uid` antes de qualquer repetição.

Repetir a mesma chave com o mesmo token, rota e corpo:

| Situação | Resposta | Efeito |
|---|---|---|
| Primeira tentativa terminou `2xx` | a resposta original, com `Idempotent-Replay: true` | nenhum evento novo |
| Primeira ainda em processamento (`status NULL`, até 5 min) | `409 IDEMPOTENCIA_EM_VOO` | aguarde e repita com a mesma chave |
| Mesma chave, corpo diferente | `409 IDEMPOTENCIA_CONFLITANTE` | não reutilize a chave |
| Primeira terminou `4xx` ou `503` | o mesmo `4xx`/`503` | chave terminal; não insiste com ela |

Se o cliente perdeu a resposta por timeout e não sabe o status, repita com a **mesma** chave: o servidor devolve o resultado original ou `409 IDEMPOTENCIA_EM_VOO`. Não gere uma chave nova depois de um timeout comum, porque isso pode criar um segundo evento. Se recebeu `503 CONFIRMACAO_PENDENTE`, siga o fluxo abaixo antes de repetir.

`503 CONFIRMACAO_PENDENTE` é o caso ambíguo: o `PUT` à Apple pode ter sido aplicado. O servidor não repete sozinho. Antes de repetir:

1. Use `details.id` e `details.uid`; um deles pode ser `null`.
2. Consulte `GET /v1/events/{id}` (ou a janela) e confira `uid`, `title` e `start`.
3. Se o evento existir, a escrita foi aplicada: encerre, sem repetir.
4. Se não existir, repita com uma **chave nova**. A chave anterior está terminal em `503` e só devolveria o mesmo erro; não a reuse.

Conferir o `id` antes de repetir evita um segundo evento com outro `UID`. O `If-None-Match: *` que o servidor envia à Apple protege o `UID` gerado; o contrato não promete deduplicação por título ou horário. `412 PRECONDICAO_FALHOU` em `POST` indica colisão de `UID`: leia de novo e não sobrescreva.

### 4.2 `POST /v1/reminders`

Corpo (`lembrete.json`), igual ao `04 §4.7`:

```json
{
  "list_id": "cal_2c8d40e6a1b9",
  "title": "Pagar conta de luz",
  "due": "2026-12-12T18:00:00-03:00",
  "notes": "Valor: R$ 180,00",
  "priority": 5
}
```

Requisição:

```bash
agenda-curl -X POST http://127.0.0.1:8787/v1/reminders \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 8b1e4d2a-6c3f-4a9d-9e0b-2f5a7c1d3e46" \
  --data-binary @lembrete.json
```

Resposta `201`, com `Location: /v1/reminders/rem_6d1f0a9c3b7e5284a1c0d9f2` (`04 §4.7`):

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

`list_id` pode ser omitido se existir exatamente uma lista de lembretes; com zero ou mais de uma, `400 PARAMETROS_OBRIGATORIOS`. A idempotência é a mesma de §4.1. `due` sem offset válido: `422 FUSO_INVALIDO`; `list_id` inválido: `404 CALENDARIO_NAO_ENCONTRADO`.

### 4.3 `POST /v1/reminders/{id}/complete`

Não leva `Idempotency-Key`: a operação é idempotente por natureza. Corpo vazio `{}` e `Content-Type: application/json`.

```bash
agenda-curl -X POST http://127.0.0.1:8787/v1/reminders/rem_6d1f0a9c3b7e5284a1c0d9f2/complete \
  -H "Content-Type: application/json" \
  -d '{}'
```

Resposta `200` (`04 §4.8`):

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

Repetir devolve `200` com `meta.already_completed: true` e a mesma data. Corpo não vazio: `400 VALIDACAO_FALHOU`; `Content-Type` diferente de JSON: `415 TIPO_CONTEUDO_INVALIDO`; id ausente: `404 LEMBRETE_NAO_ENCONTRADO`.

## 5. Guardar o token no agente

- **Arquivo 600, diretório 700.** O token fica em `$HOME/.config/apple-agenda/token`, dono é o usuário do serviço. O wrapper lê dali.
- **Nunca em variável exportada.** Não use `export TOKEN=...` em `.bashrc`, shell compartilhado, unit do systemd com `Environment=`, nem em log de CI. O processo inteiro e outros usuários do grupo podem ler.
- **Nunca no `argv`.** `curl -H "Authorization: Bearer $TOKEN"` mostra o token em `ps` e no histórico. Use o wrapper com `--config` ou `-H @arquivo`.
- **Nunca em log.** Evite `curl -v`, `--trace` e `--trace-ascii` com o token real: eles imprimem os cabeçalhos da requisição. Se precisar depurar, use um token de teste e apague o trace.
- **Um token por agente.** Token compartilhado apaga a identidade na auditoria e deve ser evitado (`02 §3.1`). Não há endpoint HTTP para criar token na v1; só a CLI local.
- **Rotação:** emita o novo com os mesmos escopos, instale no arquivo, teste uma leitura, revogue o antigo e confirme que o antigo recebe `401`. A sobreposição máxima é de 24h (`02 §3.4`).
- **Perda ou vazamento:** revogue na hora e emita outro. O token em claro aparece uma única vez; não há como recuperá-lo.
