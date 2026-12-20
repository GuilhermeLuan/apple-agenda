# 03 - Arquitetura (Fase 1)

Base: `00-contexto.md` e `01-spec.md`. Documento de desenho; **nada aqui foi implementado**. O `02-seguranca.md` existia em parte na data de escrita; em 11/12/2026 as duas marcações **[pendente segurança]** foram fechadas contra aquele documento (ver seções 5 e 6 deste arquivo). Continua aberta apenas a decisão **DS1** (usuário Unix do serviço), que só o usuário pode tomar.

> **Correção de ambiente (11/12/2026):** o item 4 do `00-contexto.md` estava desatualizado. Há rede para o PyPI e é possível criar venv com bootstrap do pip; a stack usa bibliotecas de terceiros com versões fixas, conforme a seção 3 e a seção 6.1. A restrição de "stdlib pura" foi descartada.

## 1. Visão geral

```mermaid
flowchart LR
    AG["Agente OpenBot"] -->|"HTTP 127.0.0.1:8787<br/>Bearer token"| API["API agenda (Python + venv)"]
    API --> AUTH["Auth + escopo"]
    AUTH --> VAL["Validação"]
    VAL --> DOM["Domínio: evento, lembrete, RRULE"]
    DOM --> CACHE[("SQLite: cache")]
    DOM --> CA["Adaptador CalDAV"]
    CA -->|"HTTPS + Basic"| SHARD["Shard iCloud"]
    SHARD --> APPLE[("Calendário e Lembretes")]
    API --> AUD[("SQLite: auditoria")]
    AUTH --> TOK[("SQLite: tokens")]
```

Fluxo de leitura: token → escopo → validação → cache (sincroniza se vencido) → expansão de recorrência → envelope JSON.
Fluxo de escrita: token → escopo → validação → auditoria `pending` → CalDAV → leitura de volta → auditoria `success`/`failed` → resposta.

## 2. Camadas e responsabilidades

| Camada | Responsabilidade | Não faz |
|---|---|---|
| Transporte HTTP | Escutar em `127.0.0.1:8787`, rotear, ler corpo com limite, responder JSON, `request_id` | Regra de negócio |
| Autenticação/token | Validar `Bearer`, escopo exigido, rate limit, identificar o agente pelo token | Confiar em nome de agente enviado no corpo |
| Validação | Tipos, campos obrigatórios, janela de 90 dias, fuso IANA, limites de tamanho | Chamar Apple |
| Domínio | Evento, lembrete, recorrência via `recurring-ical-events`, EXDATE/overrides, conversão de fuso | Reimplementar RRULE ou parser ICS |
| Adaptador CalDAV | Descoberta de shard, PROPFIND/REPORT/PUT/DELETE, timeouts, tradução de erro Apple | Decidir escopo ou formato de saída |
| Persistência/cache | SQLite: calendários, ICS bruto, etags, tokens, idempotência, auditoria | Guardar senha da Apple |
| Auditoria | Registrar antes/depois de toda escrita, consulta por período/agente | Ser editável pela API |
| Configuração/bootstrap | Ler env/arquivo, abrir banco, agendar purge, subir servidor | Expor segredo em resposta ou log |

## 3. Stack decidida

| Componente | Escolha | Por quê | Alternativa descartada |
|---|---|---|---|
| Servidor HTTP | `http.server.ThreadingHTTPServer` + router próprio | API pequena, sem necessidade de async/DI; menos dependência | FastAPI/Flask (instaláveis, mas sem ganho claro; mais superfície) |
| Cliente HTTP | `urllib.request` + `ssl` | stdlib, redirect e Basic auth suficientes | `requests` (instalável, mas não paga o custo extra) |
| iCalendar | `icalendar==7.3.3` | Parser/gerador RFC 5545 mantido, com `VTIMEZONE` e `X-WR-TIMEZONE` | Parser próprio (dobra, escape e fuso são armadilhas) |
| Recorrência | `recurring-ical-events==3.10.3` + `python-dateutil==4.0.0` | RRULE, EXDATE, RECURRENCE-ID e DST; a API expõe o subconjunto do ADR-004, não a biblioteca inteira | Expansor próprio (descartado; erra exceções e ordinais) |
| Fuso | `icalendar` + `zoneinfo` + tzdata | DST e histórico corretos; `VTIMEZONE` do ICS | Offset fixo `-03:00` (quebra em DST e em outros fusos) |
| Banco | `sqlite3` stdlib, modo WAL | Transação, consulta, sem serviço extra | JSON em arquivo (concorrência/perda), Postgres (sem serviço) |
| Token | 32 bytes aleatórios, hash SHA-256, comparação `hmac.compare_digest` | Simples, sem segredo reversível | Texto puro, JWT (sem lib e sem necessidade) |
| Dependências | venv isolado em `.venv` + `requirements.txt`/`requirements.lock` com versões fixas | Reprodutível, sem root, sem poluir o Python do sistema | `pip` global (sem root/ensurepip), instalar no sistema (quebra reprodutibilidade) |
| Log operacional | `logging` + `RotatingFileHandler` | Rotação nativa | Log só em stdout (perde no restart) |
| Processo | **docker compose na raiz do projeto** (`docker-compose.yml`), `restart: unless-stopped`, `init: true` | Reinício, limite de recurso e `healthcheck` declarados em arquivo; mesma configuração em qualquer máquina | Kubernetes/swarm (excesso para um serviço local) |
| Testes | `pytest` como runner + `unittest.TestCase` nas fixtures | `pytest` já roda `unittest`; um runner só | `unittest` puro (sem descoberta/parametrização) |

## 4. Estrutura de pastas planejada

Nada será criado nesta fase; a árvore serve de contrato para Back/Dados/QA.

```text
api-apple-agenda/
├── .venv/                       # Python isolado; fora de agenda/; não versionar
├── requirements.txt             # dependências diretas com versão fixa
├── requirements.lock            # pip freeze: diretas + transitivas
├── docs/                        # 00 a 04 (esta fase)
├── agenda/                      # código da aplicação
│   ├── __main__.py              # boot: config, DB, purge, servidor
│   ├── config.py                # env + arquivo, validação de config
│   ├── api/
│   │   ├── server.py            # ThreadingHTTPServer, shutdown limpo
│   │   ├── router.py            # método + path -> handler
│   │   ├── envelope.py          # ok/erro, request_id, headers
│   │   ├── handlers_health.py
│   │   ├── handlers_calendars.py
│   │   ├── handlers_events.py
│   │   ├── handlers_reminders.py
│   │   └── handlers_audit.py
│   ├── auth.py                  # token, escopo, rate limit
│   ├── validation.py            # payload, query, janela, fuso
│   ├── errors.py                # catálogo de códigos -> HTTP/mensagem
│   ├── domain/
│   │   ├── event.py             # entidade e merge de campos
│   │   ├── reminder.py          # VTODO e conclusão
│   │   ├── recurrence.py        # wrapper de recurring-ical-events/dateutil
│   │   ├── ical.py              # wrapper de icalendar (parse/geração)
│   │   └── timezones.py         # normalização UTC/local, all-day
│   ├── caldav/
│   │   ├── client.py            # urllib, Basic, timeout, retry de leitura
│   │   ├── discovery.py         # well-known -> shard, cache 24h
│   │   ├── resources.py         # PROPFIND, REPORT, PUT, DELETE
│   │   └── mapping.py           # VEVENT/VTODO <-> domínio
│   ├── storage/
│   │   ├── db.py                # conexão por thread, schema, migrações
│   │   ├── calendars_repo.py
│   │   ├── cache_repo.py        # href, etag, raw_ics, last_sync
│   │   ├── tokens_repo.py
│   │   ├── audit_repo.py
│   │   └── idempotency_repo.py
│   ├── service/
│   │   ├── events_service.py
│   │   ├── reminders_service.py
│   │   ├── audit_service.py
│   │   └── sync_service.py      # etag diff + multiget
│   └── cli/
│       ├── tokens.py            # criar/listar/revogar token (operador)
│       └── healthcheck.py       # usado pelo systemd/operador
├── deploy/
│   ├── bootstrap.sh             # venv + get-pip.py + requirements.lock
│   ├── apple-agenda.service
│   ├── apple-agenda.env.example # nomes das chaves, sem valores reais
│   └── wheelhouse/              # wheels para instalar sem PyPI (opcional)
├── tests/
│   ├── fixtures/                # .ics reais e casos de borda
│   ├── test_ical.py
│   ├── test_recurrence.py       # RRULE, EXDATE, THISANDFUTURE, DST
│   ├── test_contract.py         # rotas, envelope, códigos
│   └── test_idempotency.py
├── run.sh                       # fallback sem systemd
└── README.md
```

## 5. Estratégias obrigatórias

### 5.1 Descoberta do shard e cache

| Item | Decisão |
|---|---|
| Problema | O shard (`p171-caldav.icloud.com`) varia por conta e pode mudar. Fixar em código quebra o serviço. |
| Solução | `GET https://caldav.icloud.com/.well-known/caldav` com Basic; capturar o host final após redirect. Se a Apple responder 400/404/405 no well-known (comportamento observado em 2026-12-20), fazer `PROPFIND` autenticado no principal e usar o host do `calendar-home-set`. Guardar em `shard_cache(host, descoberto_em)`. |
| Validade | 24h. Falha de conexão, 301/404 ou host recusado em leitura: descobrir de novo e repetir **uma vez** a leitura. |
| Escrita | Sem retry após erro de shard. A `Idempotency-Key` torna seguro o reenvio pelo agente. |
| Falha total | 503 `APPLE_INDISPONIVEL`; sem lista parcial. |

### 5.2 Contorno do HTTP 400 em `calendar-query` com `time-range`

| Item | Decisão |
|---|---|
| Problema | O endpoint da Apple devolve 400 quando `calendar-query` leva `time-range`. |
| Solução | Nunca enviar `time-range`. Sincronizar por diferença de etag: `PROPFIND Depth: 1` com `getetag` para listar hrefs/etags, comparar com o cache, baixar só o que mudou com `REPORT calendar-multiget`, remover do cache hrefs que sumiram. |
| Primeira carga | `PROPFIND` + `REPORT` sem filtro; guardar `raw_ics` por recurso. |
| Filtro de data | Sempre local, após parse e expansão. |
| Cache | TTL de leitura 300s (configurável). Escrita no calendário invalida o cache daquele calendário. |
| Volume | 1.000 eventos cabem; sincronização incremental evita baixar tudo a cada chamada. |
| Apple fora do ar | 503 `APPLE_INDISPONIVEL`. **Não** servir cache velho como se fosse atual (proibido pela spec). Cache é desempenho, não disponibilidade. |

### 5.3 Expansão de RRULE (subconjunto explícito)

| Suportado | Comportamento |
|---|---|
| `FREQ=DAILY/WEEKLY/MONTHLY/YEARLY` | Obrigatório; uma regra por série |
| `INTERVAL=n` | `n >= 1`; ausente = 1 |
| `COUNT=n` | Conta ocorrências geradas **antes** de aplicar EXDATE (RFC 5545) |
| `UNTIL=...` | Inclusivo; `Z` compara em UTC, sem `Z` compara no fuso do evento |
| `BYDAY=MO,TU,...` | Permitido em `WEEKLY` e como filtro em `DAILY`. Sem ordinal (`2TU`, `-1FR`) |
| `WKST=MO` | Aceito só `MO`; qualquer outro valor é recusado |

| Recusado com 422 | Motivo |
|---|---|
| `BYSETPOS`, `BYMONTH`, `BYMONTHDAY`, `BYYEARDAY`, `BYWEEKNO` | Expansão complexa e sem caso de uso atual |
| `BYHOUR`, `BYMINUTE`, `BYSECOND` | Idem |
| `BYDAY` com ordinal (`2TU`, `-1FR`) | Exige cálculo de enésima semana |
| `RDATE` | v2; EXDATE cobre o caso atual (422 `RECORRENCIA_NAO_SUPORTADA`) |
| `RECURRENCE-ID;RANGE=THISANDFUTURE` | v2; 422 `RECORRENCIA_NAO_SUPORTADA` |
| Regra múltipla ou malformada | Sem "melhor esforço" |

As linhas de `BYSETPOS` a `BYDAY` com ordinal usam `RRULE_NAO_SUPORTADA`; `RDATE` e `RANGE=THISANDFUTURE` usam `RECORRENCIA_NAO_SUPORTADA`.

- `MONTHLY` usa o dia do mês do `DTSTART`; mês sem esse dia é pulado (ex.: dia 31 em fevereiro).
- `YEARLY` usa mês e dia do `DTSTART`; 29/02 é pulado em ano não bissexto.
- Na v1, `POST /v1/events` aceita esse mesmo subconjunto na criação; `RDATE` e `RANGE=THISANDFUTURE` retornam 422. Na leitura, a expansão usa `recurring-ical-events`; regra que a biblioteca não representar falha a consulta com 422, nunca inventa data.
- Limites de segurança: 10.000 iterações ou 10 anos de expansão por série; 1.000 ocorrências por resposta. Acima: 422 `RESULTADO_MUITO_GRANDE`.
- Regra não suportada em qualquer evento da janela: a consulta inteira falha com 422 e `details` aponta `event_id` e `rule`. Não se omite o evento nem se inventa data.

### 5.4 EXDATE e ocorrência cancelada

| Caso no ICS | Tratamento |
|---|---|
| `EXDATE` no mestre | Remove a ocorrência da expansão |
| VEVENT com `RECURRENCE-ID` e `STATUS:CANCELLED` | Remove aquela ocorrência |
| VEVENT com `RECURRENCE-ID` e dados novos | Substitui a ocorrência base (horário/local/notas) |
| `RECURRENCE-ID;RANGE=THISANDFUTURE` | Não suportado: 422 `RECORRENCIA_NAO_SUPORTADA`, para não alterar ocorrências futuras por engano |
| Override órfão (sem mestre no cache) | Ignora na lista e registra aviso no log operacional |
| `STATUS:CANCELLED` no mestre | Série inteira fora da lista |

O agrupamento é por `UID`: um mestre (sem `RECURRENCE-ID`) + N overrides. `series_id` é o id do mestre; `occurrence_id` é o `RECURRENCE-ID` normalizado em UTC.

### 5.5 Fuso

| Item | Decisão |
|---|---|
| Armazenamento | Sempre UTC no banco e no envelope (`...Z`) |
| Apresentação | Campos `*_local` no fuso pedido em `tz` |
| Padrão | `America/Sao_Paulo` (D1 da spec, ainda a confirmar) |
| Validação | `zoneinfo.ZoneInfo(tz)`; inválido → 422 `FUSO_INVALIDO` |
| `DTSTART` com `TZID` | Converter pelo `TZID`; se o `TZID` não existir no sistema, usar offset do `VTIMEZONE` quando presente; senão 422 |
| `DTSTART` em UTC | Usar direto |
| `DTSTART` flutuante | Interpretar no `tz` da requisição e marcar `floating: true` |
| Dia inteiro | `VALUE=DATE`, sem hora; `end` exclusivo (padrão iCalendar) |
| DST | Hora inexistente desloca para frente; hora ambígua usa a primeira ocorrência (`fold=0`) |

### 5.6 Idempotência de escrita

| Item | Decisão |
|---|---|
| Onde | `POST /v1/events` e `POST /v1/reminders` |
| Chave | Header `Idempotency-Key` obrigatório nos dois POST de criação; UUID do agente |
| Conclusão | `POST /v1/reminders/{id}/complete` já é idempotente pelo estado; não exige chave |
| Registro | `idempotency(key, token_id, rota, body_hash, status, resposta_json, expira_em)` |
| Repetição | Mesma chave + mesmo corpo → devolve a resposta original com header `Idempotent-Replay: true` |
| Conflito | Mesma chave + corpo diferente → 409 `IDEMPOTENCIA_CONFLITANTE` |
| Validade | 24h; purge diário |
| Escrita falha | Não é repetida pelo servidor; o agente decide. Com a mesma chave, reenviar é seguro |

### 5.7 ID estável

| Entidade | Formato | Origem |
|---|---|---|
| Calendário | `cal_` + 12 hex | SHA-256 do href canônico |
| Evento único ou mestre | `evt_` + 24 hex | SHA-256 do href do recurso `.ics` |
| Ocorrência expandida | `<id_mestre>_<RECURRENCE-ID em UTC>` | Ex.: `evt_4b1c..._20261215T170000Z`; resolve para mestre + data |
| Lembrete | `rem_` + 24 hex | SHA-256 do href do `.ics` |
| Série | id do mestre | Mesmo id do VEVENT sem `RECURRENCE-ID` |

- `UID` do iCalendar é campo separado (`uid`), não é o id da API.
- O id não muda se título ou horário mudar (depende só do href).
- Se o cache for perdido, um scan completo reconstrói o mapa id → href.
- Colisão de 96 bits é desprezível no volume previsto.

### 5.8 Timeout e retry

| Operação | Timeout | Retry |
|---|---|---|
| Conexão/TLS | 5s | Leitura: 2 tentativas |
| `PROPFIND`/`REPORT`/`GET` | 20s | 2 tentativas em timeout, conexão e 5xx; backoff 0,5s e 1,5s com jitter |
| `PUT`/`DELETE` (escrita) | 25s | **Zero** retry automático |
| 401/403 da Apple | — | Nenhum; 503 `CREDENCIAL_APPLE_INVALIDA`, saúde degradada |
| 412 da Apple | — | Nenhum; 412 `PRECONDICAO_FALHOU` |
| 404 da Apple | — | Nenhum; 404 do recurso |
| 429, 5xx ou timeout de `PUT`/`DELETE` | — | Nenhum; `503 CONFIRMACAO_PENDENTE` se a escrita pode ter sido aplicada, `503 APPLE_INDISPONIVEL`/`503 SERVICO_SOBRECARGA` se não |
| Outro 4xx da Apple | — | Nenhum; 503 `APPLE_INDISPONIVEL` só quando nada foi escrito; depois do envio, `503 CONFIRMACAO_PENDENTE` |

### 5.9 Concorrência

- Uma thread por requisição (`ThreadingHTTPServer`), sem fila.
- Uma conexão SQLite por thread; WAL; `busy_timeout=5000`.
- Um lock por calendário na sincronização, para evitar tempestade de downloads.
- Rate limit em memória por token (reinicia com o processo), conforme `02-seguranca.md` §7.2: **120 leituras/min** e **30 escritas/min**, burst 20 e 5; falha de autenticação 20/min com atraso crescente; consulta ao audit 10/min; saúde 30/min; resposta 429 com `Retry-After`. Os números anteriores (60/20, burst 10) ficam substituídos. Exclusão (F6, v1.1) e consulta de período acima de 30 dias têm limite próprio e só valem nas fases em que a função existir.
- `SIGTERM`: parar de aceitar, aguardar até 10s, fechar banco. Escrita em andamento não é interrompida no meio do PUT.

## 6. Modelo de execução no servidor

| Item | Decisão |
|---|---|
| Processo | **docker compose na raiz do projeto**, decisão do usuário em 11/12/2026: `restart: unless-stopped`, `init: true`, container sem root (uid/gid 10001), `cap_drop: ALL`, `no-new-privileges`, sistema de arquivos só leitura com `tmpfs` em `/tmp`, `stop_grace_period` de 15s para casar com o `SIGTERM` da 5.9 |
| Porta | `127.0.0.1:8787:8787`, sem publicar em interface externa (segurança §7.1) |
| Segredo | `env_file` apontando para `/etc/apple-agenda/apple-agenda.env` (600), montado só leitura; o arquivo **não** entra na imagem nem no projeto |
| Volumes | `./data` para o SQLite, `./logs` para o log rotativo; ambos com dono 10001 no host |
| Alternativa sem Docker | systemd `apple-agenda.service`, `Type=simple`, `Restart=on-failure`, `RestartSec=3`; e `run.sh` com `nohup` como último recurso |
| Usuário | no container: uid/gid 10001 (`agenda`), sem shell; no host, o mesmo uid é dono de `./data` e `./logs`. Se rodar sem Docker: usuário `agenda` dedicado, ou `openbot` com permissões restritas |
| Código | `/app` no container; `/opt/apple-agenda` (root:agenda, 750) quando sem Docker |
| Config | `/etc/apple-agenda/config.toml` (root:agenda, 640), sem segredo |
| Segredo | `/etc/apple-agenda/apple-agenda.env` (root:agenda, **600**): `APPLE_ID`, `APPLE_APP_PASSWORD` |
| Banco | `./data/agenda.db` (600); WAL e `-shm` ao lado |
| Log | `./logs/app.log`, `RotatingFileHandler` 10 MB × 5; `docker compose logs` mostra o mesmo pelo stdout |
| Auditoria | Tabela `audit_log` no SQLite, `synchronous=FULL`; purge de 90 dias no boot e a cada 24h |
| Reinício | `docker compose restart api`; auditoria sobrevive. Registro `pending` órfão vira `unknown` no boot, e o gatilho do `05-dados.md` §5 permite só essa transição |
| Saúde | `GET /v1/health` responde em <1s com o último resultado (sem chamar a Apple); verificação ativa a cada 5 min em thread própria, via CLI `healthcheck`, e `healthcheck` de TCP no compose |

Senha da Apple nunca vai para SQLite, log, resposta ou argumento de linha de comando. Confirmado por `02-seguranca.md` (B1, A01, A14): arquivo `600` fora do projeto, lido só na memória do processo, usuário dedicado `agenda`, `EnvironmentFile` do systemd, redaction de traceback, e rotação imediata no incidente com revogação da senha de app em `appleid.apple.com`. Se o serviço rodar como `openbot`, o risco A14 exige aceite escrito (decisão **DS1**).

> **Docker, estado real (11/12/2026, 00:5x):** os arquivos de empacotamento **existem** na raiz: `docker-compose.yml`, `Dockerfile`, `.dockerignore`, `requirements.txt` (6 pacotes da regra B7) e `.env.example`. O código da aplicação (`agenda/`) **não existe**, então o container sobe e sai com erro até a fase 2. O Docker **não está instalado** neste servidor, e é por isso que nada foi executado: o `docker compose config` não roda aqui. Onde houver Docker, a via systemd continua como alternativa.

**Publicação da imagem (CI):** o arquivo `.github/workflows/publish.yml` roda os testes (`pytest`, `pip-audit -r requirements.txt`, `compileall`) e constrói/publica no **GitHub Container Registry** (`ghcr.io/<dono>/apple-agenda`), pacote **público**. A autenticação usa o `GITHUB_TOKEN` do próprio repositório, sem token de Docker Hub para guardar. O job de teste roda em PR para `main`, push para `main`, tags `v*.*.*` e disparo manual; o build depende dele (`needs: test`) e falha se o `pip-audit` acusar vulnerabilidade conhecida (regra B7). Em PR a imagem é construída sem push (só validação); push para `main` publica `latest` + `sha-<commit>`; tag `v*.*.*` publica as tags de versão (`1.0.0`, `1.0`) + `sha-<commit>`; disparo manual aceita uma tag extra. Uma ação manual e única sobra: **tornar o pacote público** em GitHub, Packages, depois do primeiro push, porque o GHCR cria todo pacote como privado.

## 7. Envelope e versionamento

Sucesso:

```json
{"ok": true, "data": {}, "request_id": "req_01J..."}
```

Erro:

```json
{"ok": false, "error": {"code": "JANELA_EXCEDIDA", "message": "O período máximo por consulta é de 90 dias.", "details": {"from": "2026-01-01", "to": "2026-06-01", "dias": 151}}, "request_id": "req_01J..."}
```

| Regra | Decisão |
|---|---|
| Versão | Caminho `/v1`; mudança incompatível cria `/v2` |
| Evolução | Campo novo é aditivo e opcional; campo removido só em versão maior |
| Cabeçalhos | `Content-Type: application/json; charset=utf-8` |
| `request_id` | Gerado pelo servidor; ignora `X-Request-Id` do cliente; aparece na auditoria |
| Erro | `code` estável para máquina, `message` em pt-BR para humano, `details` sem segredo |
| Datas | ISO 8601 com offset ou `Z`; dia inteiro em `YYYY-MM-DD` |
| Nulos | Campo opcional ausente é omitido; campo anulável (ex.: `location`) vem como `null` |

## 8. ADRs

### ADR-001 - Biblioteca de calendário com versão fixa (revisado em 11/12/2026)
**Contexto:** na primeira versão deste documento não havia `pip` nem rede para o PyPI, e a decisão foi stdlib pura. Isso foi testado em 11/12/2026 e **refutado**: a rede alcança o PyPI e um venv com bootstrap do `pip` instala `icalendar`, `python-dateutil` e `recurring-ical-events` sem erro.
**Decisão:** usar as bibliotecas da seção 3, em venv isolado, com `requirements.lock` e hash, conforme a regra B7 de `02-seguranca.md`.
**Alternativa descartada:** parser ICS e expansor de RRULE escritos à mão (dobra de linha, escape, EXDATE e fuso são a parte mais fácil de errar) e `pip` global (quebra a reprodutibilidade).
**Consequência:** menos código próprio e uma cadeia de dependência a auditar. Duas das seis bibliotecas são LGPL (`recurring-ical-events` e `x-wr-timezone`), o que exige revisão jurídica se a API virar produto distribuído a terceiros.

### ADR-002 - SQLite como banco único
**Contexto:** volume de 100 a 1.000 eventos; precisa de transação, consulta e durabilidade.
**Decisão:** SQLite em WAL para tokens, cache, idempotência e auditoria.
**Alternativa descartada:** arquivos JSON (corrupção sob concorrência) e Postgres (serviço extra inexistente).
**Consequência:** uma conexão por thread e locks curtos; backup é copiar um arquivo (com `VACUUM INTO`).

### ADR-003 - Cache local de eventos com ICS bruto
**Contexto:** `time-range` devolve 400 e a Apple não oferece consulta por data.
**Decisão:** sincronizar por etag e guardar o `.ics` bruto + campos derivados.
**Alternativa descartada:** consultar a Apple em toda requisição (latência e risco de bloqueio) e cachear só campos (perde RRULE/EXDATE).
**Consequência:** primeira chamada mais lenta; leituras seguintes em milissegundos; escrita invalida o calendário afetado.

### ADR-004 - Subconjunto de RRULE com recusa explícita
**Contexto:** recorrência completa é grande e um erro de data é pior que um erro claro.
**Decisão:** suportar DAILY/WEEKLY/MONTHLY/YEARLY + INTERVAL/COUNT/UNTIL/BYDAY; recusar o resto com 422. Na v1, a criação aceita esse subconjunto; `RDATE` e `RANGE=THISANDFUTURE` são recusados com 422. Na leitura, a promessa é o que `recurring-ical-events` e `x-wr-timezone` cumprem: RRULE, EXDATE, RECURRENCE-ID e DST; se a biblioteca não representar uma regra, a consulta falha com 422 em vez de inventar data.
**Alternativa descartada:** parser completo (custo alto) e "melhor esforço" (data errada silenciosa).
**Consequência:** evento exótico bloqueia a consulta inteira; a mensagem aponta o evento e a regra para o operador decidir.

### ADR-005 - Token por agente com escopo
**Contexto:** a senha de app autentica a conta inteira e não tem escopo.
**Decisão:** token opaco de 32 bytes, hash SHA-256 no banco, escopos `<recurso>:<alias>:<ação>` (`read`, `create`, `update`, `delete`), mais `audit:read` para operador. Default deny; presets de leitura, escrita (sem delete) e exclusão (delete + read).
**Alternativa descartada:** token global (não limita dano), JWT (sem lib e sem necessidade), senha Basic por agente (reversível).
**Consequência:** emissão/revogação por CLI; `delete` é separado de `create`/`update`; token vazado é revogável sem trocar a senha da Apple.

### ADR-006 - Bind em 127.0.0.1:8787 sem TLS
**Contexto:** consumidores no mesmo host; nada exposto para fora.
**Decisão:** escutar só no loopback, HTTP puro, token Bearer.
**Alternativa descartada:** `0.0.0.0` (exposição desnecessária) e TLS autoassinado (complexidade sem ganho em loopback).
**Consequência:** outro processo local com o token consegue chamar a API; o token é o limite. Expor fora exige decisão nova e TLS.

### ADR-007 - Auditoria em SQLite, antes e depois
**Contexto:** a spec exige saber quem escreveu, o quê, e o conteúdo removido.
**Decisão:** gravar `pending` antes da chamada à Apple e atualizar para `success`/`failed` depois, com resumo antes/depois.
**Alternativa descartada:** log só em arquivo (difícil consultar por período/agente) e auditoria só depois (perde escrita que derrubou o processo).
**Consequência:** escrita mais lenta em milissegundos; no boot, `pending` vira `unknown` em vez de sumir.

### ADR-008 - ThreadingHTTPServer
**Contexto:** leitura pode esperar a Apple; uma requisição lenta não pode travar a saúde.
**Decisão:** thread por requisição, sem pool assíncrono.
**Alternativa descartada:** servidor single-thread (bloqueia) e asyncio (complexidade desnecessária para o volume).
**Consequência:** concorrência limitada pelo SO; locks de calendário e SQLite cuidam do resto.

## 9. Riscos e v2

| Risco | Impacto | Mitigação |
|---|---|---|
| Parser ICS próprio errar dobra/escape/`VTIMEZONE` | Evento ausente ou hora errada | Fixtures reais, testes de contrato, campos brutos preservados |
| RRULE fora do subconjunto | Consulta inteira em 422 | Mensagem com evento/regra; v2 avalia modo tolerante |
| Latência da primeira sincronização | p95 acima de 3s | Sync incremental por etag; cache de 300s |
| Apple limitar requisições ou revogar senha | Serviço para | Saúde degradada; sem retry de escrita; aviso claro |
| Shard mudar no meio de uma escrita | Escrita ambígua | Sem retry; `Idempotency-Key` permite reenvio seguro |
| SQLite travado sob carga | 503 pontual | WAL, `busy_timeout`, transações curtas |
| Fuso histórico sem `VTIMEZONE` utilizável | 422 ou deslocamento | Validar `TZID`; recusar em vez de chutar |
| Cache servido velho | Dado incorreto | Proibido na v1; 503 quando a Apple falha |
| Sem TLS no loopback | Processo local malicioso lê token | Permissões de arquivo; v2 avalia TLS/mTLS |

**Fica para v2:** múltiplas contas, Google, `sync-collection` (RFC 6578), modo leitura com cache explícito, `RDATE`, busca textual, anexos, convidados, webhook, TLS, interface gráfica.

## 10. Próximos passos

**Back**
- Implementar `ical.py` e `recurrence.py` primeiro, com fixtures reais; sem eles nada mais é confiável.
- Seguir o contrato `04-contrato-api.md` à risca; envelope e códigos centralizados em `errors.py`.
- Escrever o cliente CalDAV com timeout, descoberta de shard e ausência de retry em escrita.

**Dados**
- Criar schema SQLite com WAL, índices em `audit_log(ts)`, `cache(calendar_id, href)` e `idempotency(expira_em)`.
- Definir migração inicial e rotina de purge (auditoria 90 dias, idempotência 24h).
- Validar que nenhum segredo entra em tabela.

**QA**
- Casos de RRULE: COUNT com EXDATE, UNTIL inclusivo, dia 31, 29/02, DST.
- Casos de contrato: 401/403/404/409/422/429/503 e envelope.
- Teste de idempotência: mesma chave/mesmo corpo, mesma chave/corpo diferente.
- Teste com Apple simulada (fixtures), nunca escrever na agenda real nesta fase.

**Infra**
- Preparar unit systemd, usuário, diretórios e permissões 600 do segredo.
- Configurar rotação de log e verificação de saúde.
- Definir backup do SQLite e ensaio de reinício sem perda de auditoria.
