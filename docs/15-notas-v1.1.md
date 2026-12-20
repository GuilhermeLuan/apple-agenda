# Notas de versão — v1.1 (em código)

Base: v1.0.0 (`docs/14-notas-v1.0.0.md`). A v1.1 completa as funções de
escrita da agenda e facilita a operação sem abrir mão do modelo de escopo.

## O que entrou

| Item | Entrega |
|---|---|
| **F5** editar/mover evento | `PATCH /v1/events/{id}` com campos parciais, `If-Match` obrigatório (`428` sem cabeçalho, `412` com ETag vencido), preservação de propriedades desconhecidas, bloqueio de convidados/anexo (`409 EDICAO_BLOQUEADA`), escopo `occurrence`/`series` para recorrentes, auditoria com antes/depois e `SEQUENCE`/`LAST-MODIFIED` atualizados. |
| **F6** apagar evento | `DELETE /v1/events/{id}` **desligado por padrão** (`AGENDA_ALLOW_DELETE=false`), escopo `delete` separado + `read`, `If-Match`, confirmação `confirm_uid` no corpo (`400 CONFIRMACAO_OBRIGATORIA`), `scope=occurrence|series` em recorrente, limite próprio de 10/min (burst 2), audit com snapshot completo do removido; ocorrência apagada via `EXDATE`/remoção de override, sem lote (`405`). |
| Aliases configuráveis | `AGENDA_ALIAS_<ALIAS>` mapeia o alias canônico para o nome exibido no iCloud; ex.: `AGENDA_ALIAS_LEMBRETES="Lista de Casa"` faz `reminders:lembretes:*` funcionar sem renomear a lista. O alias usado nos escopos continua canônico. |
| Presets no CLI de token | `python -m agenda.cli.tokens emitir --preset leitura|escrita|exclusao --alias <alias>` ou `--todos`; expande em escopos concretos (`read`, `create`, `update`, `delete`), sem `*` armazenado. `--escopo` continua disponível. |

## Banco e contrato

- Sem migração nova: o esquema SQLite e o envelope HTTP continuam os da v1.0.0.
- `docs/04-contrato-api.md` já trazia as rotas 4.10/4.11; a implementação segue
  os códigos de erro congelados (`412 PRECONDICAO_FALHOU`, `428
  PRECONDICAO_NECESSARIA`, `409 ESCOPO_OCORRENCIA_OBRIGATORIO`/`409
  EDICAO_BLOQUEADA`, `400 CONFIRMACAO_OBRIGATORIA`). O CLI e a configuração
  de aliases estão descritos em `docs/06-interfaces.md` e `docs/09-operacao.md`.

## Operação

- `docs/09-operacao.md` foi atualizado com o deploy real no `init01` via
  Komodo (Environment, caminhos de `data/`/`logs/`, OpenBot), o mapeamento de
  aliases e os exemplos de presets.
- O F6 só deve ser ligado com token de exclusão dedicado e decisão DS4
  registrada; os controles de B8 estão cobertos por `tests/test_http_v11.py`.

## Testes

- `tests/test_http_v11.py`: contrato de PATCH/DELETE, atrito de exclusão,
  série/ocorrência/override, bloqueios de segurança, limites de taxa, aliases
  configuráveis e flag de exclusão desligada.
- `tests/test_ics.py`: preservação de `X-`, `SEQUENCE` e helpers de override/
  exclusão de ocorrência (comportamento exercitado também nos testes HTTP).
- `tests/test_tokens.py` e `tests/test_config.py`: presets do CLI e validação
  de `AGENDA_ALIAS_*`.
