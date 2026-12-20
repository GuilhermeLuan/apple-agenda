# 12 - Regressão completa da v1 e cobertura (INI-33)

Data: 2026-12-19. Comando executado neste checkout:

```bash
.venv/bin/python -m pytest -q
```

Resultado: **suíte inteira verde** (0 falhas; 1 teste histórico de conflito de
contrato agora coberto em `tests/test_recorrencia.py` e na API). Rodada duas
vezes seguidas com o mesmo resultado, sem dependência de ordem.

## Cobertura por funcionalidade

| ID | Funcionalidade | Testes de sucesso | Testes de falha/limite |
|---|---|---|---|
| F1 | Listar calendários | `test_http_v1.py::CalendariosTest::test_calendarios_filtrados_por_escopo`, `test_lembretes_no_calendarios` | `test_apple_fora_503_sem_lista_parcial`, `test_sem_read_403`, `test_seguranca_v1.py::EscopoCentralTest` |
| F2 | Listar agenda por período | `test_http_v1.py::EventosLeituraTest` (campos, série/EXDATE/override, dia inteiro, tz) | `test_barra_de_filtros_e_erros` (JANELA_EXCEDIDA, FUSO_INVALIDO, parâmetros), `test_rrule_fora_do_subconjunto_422_com_items`, `test_1000_ocorrencias_422` (em `test_security_v1.py::MaisRotasTest`), `test_evento_rdate_422` |
| F3 | Ler um evento | `test_get_evento_por_id_ocorrencia_e_cancelada` (mestre, ocorrência, cancelada) | `test_evento_de_outro_calendario_404`, id inexistente/malformado |
| F4 | Criar evento | `test_criar_evento_201_com_id_local_replay_e_audit`, `test_criar_dia_inteiro_sem_hora` | `test_validacoes_e_idempotency_key`, `test_sem_escopo_de_criacao_403_e_nada_escrito`, `test_calendario_fora_do_escopo_403`, `test_put_ambiguo_503_pendente_replay_e_audit_unknown`, `test_colisao_uid_412_terminal`, `test_put_apple_indisponivel_libera_chave` |
| F7 | Criar lembrete | `test_criar_lembrete_com_replay_e_audit`, `test_lembrete_sem_list_id_com_uma_lista` | `test_criar_validacoes`, `test_seguranca_v1.py::EscopoCentralTest` |
| F8 | Listar lembretes pendentes | `test_listar_pendentes_ordenados_sem_data_por_ultimo`, `test_listar_sem_data_fica_por_ultimo` | `test_list_id_e_escopo` |
| F9 | Concluir lembrete | `test_complete_idempotente_e_audit` (duas chamadas, `already_completed`, audit) | `test_complete_erros_de_corpo_e_404`, `EscopoCentralTest` |
| F10 | Saúde do serviço | `SaudeAuthTest::test_health_token_valido_200`, `SaudeAtivaTest::test_verificar_saude_ok_e_degradado_sem_chamar_apple_no_endpoint` | `SaudeAuthTest::test_health_sem_token_401_com_envelope`, `test_revogado_e_expirado_401`, `HealthSemBancoTeste`/`HealthBancoVazioTeste` em `test_server.py` |
| F11 | Auditoria consultável | `AuditoriaHttpTest::test_consultar_sem_notas_e_com_filtros`, `test_cursor_nao_repete_nem_pula` | `test_audit_sem_escopo_403_e_post_405`, `test_limites_e_janela`, `test_repo.py::TestAudit`, `test_db.py::TestAuditoria` |
| F12 | Token com escopo | `SaudeAuthTest`, `EscopoCentralTest`, `test_tokens.py` | `EscopoCentralTest::test_tabela_de_rotas_nega_token_so_leitura`, `test_audit_read_nao_acessa_agenda`, `test_alias_fora_do_escopo_nao_vaza_na_listagem` |

## Cobertura transversal

- **Idempotência (INI-21):** `test_repo.py::TestIdempotency` e
  `test_security_v1.py::IdempotenciaHttpTest` (replay 2xx, erro terminal,
  conflito, em voo, órfão de crash no boot, chave independente por rota).
- **Escrita sem retry/confirmação (INI-24/26):** `test_caldav.py` e
  `test_http_v1.py` cobrem `PUT` único, parse-back, leitura de volta, 412,
  503 `APPLE_INDISPONIVEL` (chave livre) e 503 `CONFIRMACAO_PENDENTE`.
- **Segurança/HTTP:** `test_security_v1.py` cobre 401/403/409/413/415/421/429/431,
  JSON estrito, Origin/Host, redaction e log.
- **Saúde ativa:** `test_security_v1.py::SaudeAtivaTest` cobre estado ok,
  credencial inválida, Apple fora, endpoint sem chamar Apple e alerta único.
- **Recorrência (INI-16):** `tests/test_recorrencia.py` (sem `xfail`) cobre
  BYDAY, mensal dia 31, 29/02, COUNT, UNTIL inclusivo/UTC, EXDATE, override,
  DST, intervalo, série sem fim, BYSETPOS recusado e cancelamento.
- **Backup cifrado (DS5/INI-38):** `tests/test_backup_crypto.py` cobre criação,
  cifragem, restauração, quick_check, permissão 600, chave insegura e chave
  errada.

## Rodada real curta (2026-12-20, autorizada pelo usuário)

Executada contra a conta iCloud real com `.env` local em modo `600`, banco e
tokens temporários isolados (removidos ao final; nenhum segredo foi impresso
em log, resposta ou documento). A rodada achou duas diferenças entre a Apple
real e o simulador, corrigidas com testes:

- `GET https://caldav.icloud.com/.well-known/caldav` responde **400** na Apple
  real. `descobrir_shard` agora faz fallback para `PROPFIND` autenticado no
  principal e obtém o host do shard pelo `calendar-home-set`
  (`tests/test_caldav.py::test_well_known_400_usa_propfind_do_principal`).
- `PROPFIND Depth: 1` devolve a própria coleção do calendário junto com os
  `.ics`; `_ler_recursos` descarta `href` terminado em `/`. Sem isso o
  `calendar-multiget` incluía a coleção e ficava pendurado até o timeout
  (fixture `RECURSOS_XML` atualizada).
- O `.env` real na raiz quebrou o teste `test_sem_credencial_falha` por
  vazamento de `cwd`; `LoadSettingsTeste` agora roda em diretório temporário.

Resultados observados na API (`v1.0.0`, shard `p171-caldav.icloud.com`):

| ID | Verificação | Resultado |
|---|---|---|
| F10 | `GET /v1/health` após verificação ativa | 200 `ok`; `apple_credential=ok`, `caldav=ok` (2,7 s) |
| F1 | `GET /v1/calendars` | 200; 4 calendários: Pessoal, Trabalho, Faculdade, Estudos |
| F2 | `GET /v1/events` em 2026-12-13..2026-12-27 | 200; 35 ocorrências |
| F3 | `GET /v1/events/{id}` de uma ocorrência | 200; id e título conferem |
| F4 | `POST /v1/events` em Pessoal com `Idempotency-Key` | 201; `Location`/id/UID/título/calendário conferem |
| F4 | Replay do mesmo POST/chave | 201 com `Idempotent-Replay: true` e mesmo id |
| F3 | Leitura de volta e listagem do evento de teste | 200; título confere e id aparece na janela |
| F11 | `GET /v1/audit` com token de operador | 200; `event.create` `success` encontrado |
| F4/F6 | Limpeza: `DELETE` CalDAV direto com `If-Match`, depois sync | removido; `ausente_no_propfind=true`; GET posterior 404 `EVENTO_NAO_ENCONTRADO` |
| F8 | `GET /v1/reminders` | 200, porém `count=0`: na rodada a lista aparecia como `Lembretes ⚠️` e não casava com o alias fixo `lembretes`. Reverificação real em 2026-12-20: o CalDAV ainda retorna o displayname `Lembretes ⚠️` (a interface mostra "Lembretes"); com `AGENDA_ALIAS_LEMBRETES` apontando para o valor real, a API enxerga a lista (`total=2` pendentes) |

Pendências da rodada real: a lista pode ser mapeada para o alias canônico
`lembretes` por `AGENDA_ALIAS_LEMBRETES` (v1.1, `docs/09-operacao.md`) sem
renomear a lista no iCloud. Na reverificação real de 2026-12-20 o CalDAV ainda
retornou `Lembretes ⚠️`; com esse valor configurado, `GET /v1/reminders`
retornou 200 e `total=2` pendentes. F7/F8/F9 reais ainda precisam de uma rodada
com o mapeamento aplicado no ambiente. O evento de teste foi removido por
`DELETE` CalDAV direto, fora da API, porque na ocasião F6 ainda não estava no
código; na v1.1 a exclusão pela API fica coberta por `tests/test_http_v11.py`
e desligada por padrão. O evento de teste foi
removido por `DELETE` CalDAV direto, fora da API, porque na ocasião F6 ainda
não estava no código; na v1.1 a exclusão pela API fica coberta por
`tests/test_http_v11.py` e desligada por padrão.

## O que NÃO foi testado nesta rodada

- **Apple real:** a rodada curta de 2026-12-20 cobriu F10/F1/F2/F3/F4/F11 e
  leitura de F8; F7/F9 reais e a lista de lembretes com alias válido seguem
  pendentes (ver acima). Nenhum teste automatizado toca a agenda real (S26).
- **Deploy/container:** a v1.0.0 foi publicada no GHCR e está rodando no
  `init01` via Komodo desde 2026-12-20, com `network_mode: host`, data/logs do
  host em `/home/guilherme/komodo/root/stacks/apple-agenda` com dono
  `10001:10001` e segredos no Environment do Komodo; OpenBot acessou a API com
  sucesso. O healthcheck do compose foi validado no deploy; o plano de volta
  atrás está em `docs/09-operacao.md`.
- **Decisões de operação:** DS1 (usuário dedicado `agenda`) e DS5 (backup
  cifrado) decididas em 2026-12-19; a restauração automatizada foi testada
  (S23). A criação do usuário/donos no servidor (S25) depende do deploy.
- **v1.1:** edição (F5/PATCH) e exclusão (F6/DELETE) entraram no código e
  estão cobertas com Apple simulada em `tests/test_http_v11.py`; a rodada real
  de F5/F6 e paginação/filtros extras do audit ficam para a próxima rodada. A
  exclusão segue desligada por padrão (`AGENDA_ALLOW_DELETE=false`).
- **Carga concorrente real:** semáforo/fila da Apple existem no código, mas
  não houve teste de carga dedicado (S17/S18 parcial).
- **Dependências:** `pip-audit` não rodou neste ambiente; o CI está configurado
  para executá-lo em PR/tag.
