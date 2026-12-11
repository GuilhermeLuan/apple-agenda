# 08 — Congelamento do contrato (INI-8)

**Auditado:** `04` no main `2f3fe67`, contra `03`, `05`, `06` e `02` (normativo), mais o esqueleto já no main. Nenhum código foi alterado; a agenda real não foi tocada.

**Veredito: congelado com ressalvas.** As 11 rotas, os ids opacos, o envelope e o cursor estão corretos. O `04` atual não pode ser implementado sem R1–R7.

## 1. Rotas

Legenda: `E:a:r/c/u/d` = `events:<alias>:read|create|update|delete`; `R:l:r/c/u` = `reminders:lembretes:...`; `audit:read` é separado. `Authorization: Bearer` em todas. `calendar_id` é opaco; o servidor resolve `calendar_id` → `href` → alias na config. `obr.` = obrigatório; `opc.` = opcional.

| Rota | Escopo | Entrada | Saída | Erros | Observação |
|---|---|---|---|---|---|
| `GET /v1/health` | qualquer token | — | `200 {status,version,server_time,checks}`; `degraded` = 200 | 401,421,429,503 `BANCO` | checks ok/error/unknown; não chama Apple; D1 |
| `GET /v1/calendars` | `E:a:r`/`R:l:r` | — | `200 {items[]}` só permitidos | 401,403,429,503 `APPLE` | sem lista parcial; D1 |
| `GET /v1/events` | `E:a:r` | obr. `from,to`; opc. `tz,calendar_id` | `200 {window,count,items[]}` por `start`, desempate `id` | 400,401,403,404,422,429,503 `APPLE` | 90d; 1.000/1 MiB; 404 id/403 escopo; D3/D8 |
| `GET /v1/events/{id}` | `E:a:r` | obr. `id`; opc. `tz` | `200` objeto completo | 401,403,404,422,429,503 | mestre/ocorrência; `revision` = ETag verbatim; D9 |
| `POST /v1/events` | `E:a:c` | obr. `calendar_id,title,start,end`; opc. `timezone,all_day,location,notes`; `Idempotency-Key` | `201` + `Location` + objeto completo | 400,401,403,404,409,412,415,422,429,503 | sem `recurrence` v1; UID servidor; `If-None-Match: *` no PUT à Apple; PUT ambíguo 503; D3/D6/D7 |
| `GET /v1/reminders` | `R:l:r` | opc. `list_id,tz,limit` (100/500) | `200 {items[]}` pendentes, `due` asc/nulos fim, `count`,`meta.total/has_more` | 400,401,403,404,422,429,503 `APPLE` | só pendentes; spec 500; D8 |
| `POST /v1/reminders` | `R:l:c` | obr. `title`; opc. `list_id,due,notes,priority`; `Idempotency-Key` | `201` + `Location` + objeto completo | 400,401,403,404,409,412,415,422,429,503 | `list_id` omitido = 1 permitida; 0/>1 = 400; D1/D6 |
| `POST /v1/reminders/{id}/complete` | `R:l:u` | obr. `id`; corpo `{}` | `200` objeto completo + `meta.already_completed` | 401,403,404,429,503 | idempotente por estado; sem chave; D8 |
| `GET /v1/audit` | `audit:read` | opc. `from,to,agent,action,limit,cursor`; default 24h | `200 {items[],has_more,next_cursor}` | 400,401,403,429,503 `BANCO` | só escrita; `target.alias/uid`; `to` exclusivo; D5 |
| `PATCH /v1/events/{id}` (v1.1) | `E:a:u` | obr. `id,If-Match`; `scope` se recorrente; parciais | `200` objeto completo | 400,401,403,404,409,412,415,422,428,429,503 | não muda UID/calendário; convidados 409; `recurrence:null`+overrides 409; D2/D3 |
| `DELETE /v1/events/{id}` (v1.1) | `E:a:d`+`E:a:r` | obr. `id,If-Match`; corpo `{"confirm_uid"}`; `scope` se recorrente | `200 {deleted,overrides}` | 400,401,403,404,409,412,415,428,429,503 | 1 evento/chamada; sem lote 405; audit por recurso; D2 |

**Nomes:** 400 `PARAMETROS/JANELA/VALIDACAO/CONFIRMACAO/REQUISICAO`; 409 `ESCOPO_OCORRENCIA/IDEMPOTENCIA/EDICAO`; 412 `PRECONDICAO_FALHOU`; 422 `FUSO/RRULE/RECORRENCIA/RESULTADO`; 428 `PRECONDICAO_NECESSARIA`; 503 `APPLE/CREDENCIAL/BANCO/CONFIRMACAO_PENDENTE/SOBRECARGA`.

**Global:** `Host` exato (421), `Origin` recusado (403), sem `HEAD/OPTIONS/TRACE` (405), corpo >64 KiB (413), `Content-Type` errado (415), headers >8 KiB/50 (431), 429 com `Retry-After`. Resposta: `no-store`, `nosniff`, CSP `default-src 'none'`, `X-Request-Id`, `X-API-Version: 1`.

## 2. Divergências

| # | Divergência (evidência) | Correção |
|---|---|---|
| D1 | **Escopos.** `04 §2 L35-43`/`§3 L47-59`: `read/write/delete` globais e audit com qualquer `read`. `02 §3.2 L109-134`: `<recurso>:<alias>:<ação>` + `audit:read`; `06 §4 L106-109`/`agenda/tokens.py L39` já implementam; `agenda/server.py L265` health com `scopes=("read",)`, que nenhum token válido tem. | Reescrever §2/§3; health = qualquer token; audit = `audit:read`; listas por alias; 403 escopo/404 id; corrigir health. |
| D2 | **Escrita segura (v1.1).** `04 §4.10 L458`: `If-Match` opcional/409; `§4.11 L500`: só `confirm=true`, sem `If-Match`/UID. `02 §3.3 L143-144/L153-159`, `§5.3 L283`, S09/S10: 428/412 e UID (400); `agenda/errors.py L37` alias 409. | `If-Match` obrigatório; 428 `PRECONDICAO_NECESSARIA`; 412 `PRECONDICAO_FALHOU` (ETag vencido/UID existente); DELETE com `confirm_uid` e `delete`+`read`; resposta completa; Apple 412→412; remover `CONFLITO_VERSAO`. |
| D3 | **Recorrência.** `04 §4.5 L275` aceita RRULE na criação v1; `02 §3.3 L168`/`§5.1 L256` proíbem RRULE cru; spec F4 L34 não pede. `03 §3 L46` diz que a lib cobre BYSETPOS/ordinal/RDATE/THISANDFUTURE, mas `§5.3 L153-161`/ADR-004 L311 recusam; `04 §4.3` recusa RDATE/THISANDFUTURE. | v1 POST 422 `RECORRENCIA_NAO_SUPORTADA`; v1.1 allowlist. Leitura expande o que a lib cobre; só `RANGE=THISANDFUTURE` fica 422. Atualizar 03 §5.3/ADR-004 e 04 §4.3/§5. |
| D4 | **Catálogo/validação.** `04 §5 L554`: 28 sem duplicidade; faltam 412,428,409 edição,415,431,503 fila. `VALIDACAO_FALHOU` L528 é 400, mas `02 §5.1 L241` exige 422; spec F4/F7 pede 400 para ausente. | 400 `PARAMETROS` para ausente/vazio; 422 `VALIDACAO` para inválido; catálogo §3. |
| D5 | **Auditoria.** `04 §4.9 L433/L450-460` sem `alias/uid`; `02 §5.4 L297`/`§6.1 L305` exigem; `05 §3 L159-175` tem. `to` L440 inclusivo vs `05 §9 L388` exclusivo; `limit` 200 vs 100 (`02 §6.2`/S20); cursor L581 sem filtro. | `target.alias/uid`; `from` incl./`to` excl.; UTC `Z`; `limit` 50/100; cursor com fingerprint; keyset `(ts,audit_id)`. |
| D6 | **Idempotência.** `04 §4.5 L298`/`§4.7` só conflito; `05 §9 L405-427` tem 3 casos, mas órfão L427 vira `failed` (não é valor de `status INTEGER` L150; o crash pode ter aplicado o PUT) e a PK L154 não inclui `rota`. Corpo canônico indefinido. | PK `(chave,token_id,rota)`; hash canônico; replay/`EM_VOO`/conflito/4xx/503; órfão `unknown`+503; `Idempotent-Replay`. |
| D7 | **Apple 503.** `04 §5 L547`: APPLE “Nada foi alterado” para timeout/4xx; num PUT sem resposta é falso. `03 §5.8 L232` manda 4xx→503, impedindo 412/404. | APPLE só se nada foi escrito; `CONFIRMACAO_PENDENTE` para PUT/DELETE ambíguo, com `uid`/`id`; 412→412, 404→404, 401/403→`CREDENCIAL`; fila/circuito 503. |
| D8 | **Envelope/respostas/limites.** `04 §1 L18` fixa `meta`, mas `06 §3 L80-89`/`agenda/envelope.py` omitem; writes `§4.5/§4.7/§4.8/§4.10` parciais e DELETE L512 resumo vs spec F4/F6/F7/F9. Lembretes 200 vs 500 (spec §5 L47); `notes` 4.000 vs 8.000 (`02 §5.1 L249`); rate 60/20 vs 120/30 (`02 §7.2`/`03 §5.9`); faltam 415/431 e regras de 421/403/405, 1 MiB/2 KiB/8 KiB; >1 MiB é 500 em `02 §5.1 L238`, mas o cliente precisa de 422 `RESULTADO_MUITO_GRANDE`; timeout de leitura 10s não cobre sync de 20s. Health `04 §3 L49` exige `read`, mas `02 F10`/`06 §4 L128` dizem qualquer token. | `meta` opcional; write devolve objeto de GET; DELETE completo+overrides; 500 lembretes com `meta.total/has_more`; audit 100; adotar 02 §5.1/§7.2; health sem escopo; timeout 35s. |
| D9 | **Menores.** `03 §3 L53` `unittest` vs `06 §10 L227`/`pyproject.toml` `pytest`; path `05 §0 L7` `/var/lib` vs `03 §6 L255` `./data` vs `06 §1` `data/`; `04 §4.5 L292` `revision` com aspas dentro do JSON; `Idempotency-Key` L254 UUID vs `02 §5.1 L257` 8-128. | Alinhar 03/05/06; `revision` = ETag verbatim; chave 8-128. |

## 3. Catálogo final

Os 28 do §5 estão completos e sem duplicidade. O congelamento fica com **32 de negócio + 4 de transporte = 36**: `CONFLITO_VERSAO` sai e cinco casos reais entram. `UID_JA_EXISTE`, `CURSOR_INVALIDO` e `PROPRIEDADE_NAO_PRESERVAVEL` ficam em `details.motivo`/`details.campo`.

| HTTP | Códigos |
|---|---|
| 400 | `REQUISICAO_INVALIDA`, `PARAMETROS_OBRIGATORIOS`, `JANELA_EXCEDIDA`, `CONFIRMACAO_OBRIGATORIA†`, `IDEMPOTENCY_KEY_AUSENTE` |
| 401 | `TOKEN_AUSENTE`, `TOKEN_INVALIDO` |
| 403 | `ESCOPO_INSUFICIENTE`, `ORIGEM_PROIBIDA` |
| 404 | `ROTA_NAO_ENCONTRADA`, `EVENTO_NAO_ENCONTRADO`, `LEMBRETE_NAO_ENCONTRADO`, `CALENDARIO_NAO_ENCONTRADO` |
| 405 | `METODO_NAO_PERMITIDO` |
| 409 | `ESCOPO_OCORRENCIA_OBRIGATORIO`, `IDEMPOTENCIA_CONFLITANTE`, `IDEMPOTENCIA_EM_VOO`, `EDICAO_BLOQUEADA*` |
| 412 | `PRECONDICAO_FALHOU*` |
| 413 | `PAYLOAD_EXCEDIDO` |
| 415 | `TIPO_CONTEUDO_INVALIDO*` |
| 421 | `HOST_INVALIDO` |
| 422 | `VALIDACAO_FALHOU†`, `FUSO_INVALIDO`, `RRULE_NAO_SUPORTADA`, `RECORRENCIA_NAO_SUPORTADA`, `RESULTADO_MUITO_GRANDE` |
| 428 | `PRECONDICAO_NECESSARIA*` |
| 429 | `LIMITE_REQUISICOES` |
| 431 | `CABECALHOS_EXCEDIDOS*` |
| 500 | `ERRO_INTERNO` |
| 503 | `APPLE_INDISPONIVEL†`, `CREDENCIAL_APPLE_INVALIDA`, `BANCO_INDISPONIVEL`, `CONFIRMACAO_PENDENTE†`, `SERVICO_SOBRECARGA*` |

`*` novo; `†` alterado (`VALIDACAO_FALHOU` passa de 400 para 422; `CONFIRMACAO_OBRIGATORIA` passa a exigir UID; `APPLE`/`CONFIRMACAO_PENDENTE` mudam de escopo). `CONFIRMACAO_OBRIGATORIA` cobre `confirm_uid` ausente/divergente; `EDICAO_BLOQUEADA` cobre convidados/anexo, propriedade não preservável e série com overrides; `APPLE` só quando nada foi escrito. Mensagens novas/alteradas: `CONFIRMACAO_OBRIGATORIA` “Para apagar, envie o UID do evento em confirm_uid. A exclusão é definitiva.”; `EDICAO_BLOQUEADA` “Este evento não pode ser alterado com segurança: {motivo}.”; `PRECONDICAO_FALHOU` “O recurso mudou ou o identificador já existe; leia de novo.”; `PRECONDICAO_NECESSARIA` “Envie If-Match com a revision lida.”; `TIPO_CONTEUDO_INVALIDO` “Envie Content-Type: application/json.”; `SERVICO_SOBRECARGA` “Serviço sobrecarregado; tente em alguns segundos.”; `CABECALHOS_EXCEDIDOS` “Cabeçalhos demais ou grandes demais.”; `APPLE` “A operação não foi aplicada.”; `CONFIRMACAO_PENDENTE` “A escrita pode ter sido aplicada; confira antes de repetir.”

## 4. Cursor da auditoria

Confirmo o keyset de `05 §9`: `(ts, audit_id)` é estável porque `audit_id` é `AUTOINCREMENT` e desempata o mesmo segundo.

| Item | Decisão |
|---|---|
| Ordem | `ts DESC, audit_id DESC`; nunca `OFFSET`. |
| Cursor | `base64url` de `v1`, `ts`, `audit_id` e `fingerprint`; opaco, ≤200 chars. |
| Filtro | `fingerprint` = SHA-256 de `from,to,agent,action`; cursor com filtro diferente → 400 `REQUISICAO_INVALIDA`. |
| Página | `(ts,audit_id) < (cursor_ts,cursor_id)`; `limit+1` para `has_more`; `from` incl./`to` excl.; UTC `Z`; limite 50/100. |
| Repetir/pular | Sem repetição: empate de segundo é desempatado por `audit_id`. Linha nova fica antes do cursor, fora das páginas seguintes. O purge pode remover linha antiga antes de aparecer; única perda, por desenho. |

## 5. Idempotência e 503 da Apple

**Idempotência:** chave por `(chave, token_id, rota)`; corpo canônico = `json.loads` sem chave duplicada, `json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)`, SHA-256; chave 8-128 chars. Só 2xx faz replay; o servidor nunca repete PUT/DELETE sozinho.

| Caso | Condição | Resposta | Banco |
|---|---|---|---|
| Replay | mesma chave/token/rota/corpo, `status` 2xx | original + corpo + `Idempotent-Replay: true` | não altera |
| Em voo | mesma chave/corpo, `status NULL`, ≤5 min | 409 `IDEMPOTENCIA_EM_VOO` | não altera |
| Conflito | corpo ou rota diferente | 409 `IDEMPOTENCIA_CONFLITANTE` | não altera |
| Terminal | mesma chave/corpo, `status` 4xx ou 503 | replay do 4xx/503 | não altera |
| Antes do envio | DNS/TLS/conexão antes do PUT | 503 `APPLE` | apaga a linha; chave livre |
| Órfão | `status NULL`, >5 min no boot | 503 `CONFIRMACAO_PENDENTE` | `status=503` + erro; audit `unknown` |

**Apple:** `APPLE` só quando é certo que nada foi escrito. `CONFIRMACAO_PENDENTE` quando o PUT/DELETE pode ter sido aplicado; devolve `uid` e `id` quando conhecido.

| Falha | Retry | Resposta |
|---|---|---|
| DNS/TLS/conexão ou 400/outro 4xx antes do envio | 0 | 503 `APPLE`; chave livre |
| GET timeout/5xx | 2 | 503 `APPLE`; nada escrito |
| PUT/DELETE timeout/5xx | 0 | 503 `CONFIRMACAO_PENDENTE`; chave 503; audit `unknown` |
| 401/403 | 0 | 503 `CREDENCIAL`; chave livre |
| 412 / 404 | 0 | 412 `PRECONDICAO` / 404 do recurso; chave terminal |
| 429/circuito/fila cheia | 0 | 503 `APPLE`/`SOBRECARGA` + `Retry-After` |

## 6. Ressalvas

- **R1 (D1)** Escopos: `04 §2/§3` e health; dono Arquiteto/Segurança; bloqueia auth.
- **R2 (D2)** Escrita v1.1: 412/428 e UID; dono Back/QA; bloqueia PATCH/DELETE.
- **R3 (D3)** Recorrência: remover do POST v1 e ampliar leitura; dono Back; bloqueia POST `/v1/events`.
- **R4 (D4)** Catálogo/validação: 36 códigos e 400/422; dono Back; bloqueia testes.
- **R5 (D5/D6)** Audit/idempotência: alias/uid, cursor, PK com rota, órfão `unknown`; dono Dados/Back; bloqueia escrita.
- **R6 (D7)** Apple: tabela de 503 e 4xx; dono Back; bloqueia escrita.
- **R7 (D8)** Envelope/limites: `meta`, respostas completas, 500 lembretes, 8.000 notas, 120/30, headers; dono Back/QA; bloqueia volume.
- **R8 (D9)** Menores: pytest, path, aspas do ETag, chave 8-128; dono Infra/Dados; não bloqueia rota.

**Para virar congelado:** aplicar R1–R7 no `04/03/05/06` e em `agenda/errors.py`; QA ajusta S09/S10/S20. F6/DELETE continua v1.1 e depende de DS4/B8; não bloqueia a v1. O fuso D1 segue `America/Sao_Paulo` como default de config, não de contrato.

**Veredito final: congelado com ressalvas.** Nenhuma rota de escrita antes de R1–R6; health/calendars após R1; events read após R1/R3/R7.
