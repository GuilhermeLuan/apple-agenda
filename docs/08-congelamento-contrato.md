# 08 - Fechamento do contrato (INI-43)

**Base:** `04` no main `2e93a27`, mais as edições da INI-43. Só documentos foram alterados; nenhum código foi tocado. `pytest -q` segue verde.

**Veredito: congelado com ressalva.** As oito ressalvas estão fechadas no contrato. Restam duas pendências de código, sem mudança de contrato: o escopo de `health` em `agenda/server.py` e o catálogo de `agenda/errors.py`. Nenhuma exige decisão do usuário.

## 1. As oito ressalvas

| # | Estado | O que ficou | Evidência |
|---|---|---|---|
| R1 | **fechada com ressalva** | Escopos `<recurso>:<alias>:<ação>` nos documentos de contrato/segurança (02-06); `04 §3` deixou de usar `read/write/delete` como escopo e passou a usar a ação; `audit:read` separado; saúde sem escopo. `00/01` usam linguagem de produto (ler/criar/apagar), não definem escopo. Código: `agenda/tokens.py` já é granular, mas `agenda/server.py:265` ainda registra health com `scopes=("read",)`. | `04 §2/§3`; `03` ADR-005; `06 §4`; `agenda/server.py:265` |
| R2 | **fechada** | `If-Match` obrigatório: 428 ausente, 412 vencido; 409 não é mais usado para ETag e fica para série, edição bloqueada e idempotência. DELETE exige `If-Match` e `confirm_uid` no corpo; 400 se ausente/diferente. Convidados/anexo e série com overrides: 409 `EDICAO_BLOQUEADA`. | `04 §3/§4.10/§4.11/§5`; `02 §3.3/§5.3` |
| R3 | **fechada** | v1 aceita RRULE simples (`FREQ`, `INTERVAL`, `COUNT`/`UNTIL`, `BYDAY`, `WKST=MO`) na criação; `RDATE` e `RANGE=THISANDFUTURE` retornam 422. Leitura promete só o que `recurring-ical-events` e `x-wr-timezone` cumprem; isso está no ADR-004. | `04 §4.3/§4.5/§5`; `02 §3.3/§5.1`; `03 §5.3/ADR-004` |
| R4 | **fechada com ressalva** | Catálogo em 36 códigos (32 de negócio + 4 de transporte); `VALIDACAO_FALHOU` fica 400, `FUSO_INVALIDO` fica 422; entram 412, 415, 428, 431, 409 de edição e 503 de sobrecarga; `CONFLITO_VERSAO` sai. `agenda/errors.py` ainda tem o catálogo antigo. | `04 §5`; `02 §5.1`; `agenda/errors.py` |
| R5 | **fechada** | Auditoria com `target.alias/uid`, `to` exclusivo e `limit` 50/100; cursor por `audit_id` (único/estável), com fingerprint dos filtros na API; sem repetição/pulo com filtro fixo, purge é a única perda. Idempotência com PK `(chave, token_id, rota)`, corpo canônico e órfão `status=503` + `CONFIRMACAO_PENDENTE`, audit `unknown`. | `04 §4.9/§4.12`; `05 §3/§9/§10` |
| R6 | **fechada** | `APPLE_INDISPONIVEL` só quando nada foi escrito; `CONFIRMACAO_PENDENTE` quando PUT/DELETE pode ter sido aplicado, com `uid`/`id` para consultar; Apple 412/404 preservados; 401/403 viram `CREDENCIAL_APPLE_INVALIDA`; fila cheia/circuito viram `SERVICO_SOBRECARGA`. | `04 §4.13/§5`; `03 §5.8` |
| R7 | **fechada** | `meta` opcional; writes devolvem objeto completo; DELETE devolve removido + overrides; lembretes com `limit` 100/500 e `meta.total/has_more`; notas 8.000; rate 120/30; 1 MiB vira 422; cabeçalhos 8 KiB/50 e URL 2 KiB; timeout 35s/25s; health sem escopo. | `04 §1/§4.5-§4.11/§6`; `06 §3`; `02 §5.1` |
| R8 | **fechada** | `pytest` como runner (com `unittest.TestCase` nas fixtures); banco em `./data/agenda.db`; `revision` é o ETag verbatim, com aspas; `Idempotency-Key` de 8 a 128 caracteres. | `03 §3`; `05 §0`; `04 §1/§4.5/§4.7` |

## 2. O que mudou em cada documento

| Documento | Mudanças |
|---|---|
| `04-contrato-api.md` | §1: `meta` opcional, `revision` verbatim, `Idempotency-Key` 8-128. §2/§3: escopos granulares, ação na rota, health sem escopo, `audit:read`, erros por rota. §4.5/§4.7/§4.8/§4.10/§4.11: respostas completas, 428/412/409, DELETE com `confirm_uid`, RRULE v1. §4.9: `alias/uid`, `to` exclusivo, 50/100, cursor `audit_id`. §4.12/§4.13: idempotência e Apple. §5: 36 códigos. §6: 500 lembretes, 8.000 notas, 120/30, 1 MiB→422, 35s/25s, headers/URL. |
| `02-seguranca.md` | §3.3: edição aceita o subconjunto do ADR-004. §5.1: JSON 400 (`REQUISICAO_INVALIDA`/`VALIDACAO_FALHOU`), resposta 1 MiB→422, convidados 400/409, recorrência v1, volume 422. §5.3: UID/calendário imutável 400. |
| `03-arquitetura.md` | §3: biblioteca de recorrência não é a promessa da API; testes com pytest. §5.3: `RANGE=THISANDFUTURE` recusado; v1 criação/leitura explícitas. §5.8: 412/404 preservados, escrita ambígua vira `CONFIRMACAO_PENDENTE`. ADR-004: promessa de leitura. ADR-005: escopos granulares. |
| `05-dados.md` | §0: `./data/agenda.db`. §3: PK `(chave, token_id, rota)`. §9: cursor `audit_id` + fingerprint na API, consultas com `rota`, órfão 503/`unknown`. §10: registro da correção. |
| `06-interfaces.md` | §2: constantes novas, sem `ETAG_DESATUALIZADO`. §3: `ok(data, request_id, meta=None)`, `meta` só quando não vazio. |
| `08-congelamento-contrato.md` | Esta ata de fechamento. |

## 3. Catálogo final: 36

| HTTP | Códigos |
|---|---|
| 400 | `REQUISICAO_INVALIDA`, `PARAMETROS_OBRIGATORIOS`, `JANELA_EXCEDIDA`, `CONFIRMACAO_OBRIGATORIA`, `IDEMPOTENCY_KEY_AUSENTE`, `VALIDACAO_FALHOU` |
| 401 | `TOKEN_AUSENTE`, `TOKEN_INVALIDO` |
| 403 | `ESCOPO_INSUFICIENTE`, `ORIGEM_PROIBIDA` |
| 404 | `ROTA_NAO_ENCONTRADA`, `EVENTO_NAO_ENCONTRADO`, `LEMBRETE_NAO_ENCONTRADO`, `CALENDARIO_NAO_ENCONTRADO` |
| 405 | `METODO_NAO_PERMITIDO` |
| 409 | `ESCOPO_OCORRENCIA_OBRIGATORIO`, `IDEMPOTENCIA_CONFLITANTE`, `IDEMPOTENCIA_EM_VOO`, `EDICAO_BLOQUEADA` |
| 412 | `PRECONDICAO_FALHOU` |
| 413 | `PAYLOAD_EXCEDIDO` |
| 415 | `TIPO_CONTEUDO_INVALIDO` |
| 421 | `HOST_INVALIDO` |
| 422 | `FUSO_INVALIDO`, `RRULE_NAO_SUPORTADA`, `RECORRENCIA_NAO_SUPORTADA`, `RESULTADO_MUITO_GRANDE` |
| 428 | `PRECONDICAO_NECESSARIA` |
| 429 | `LIMITE_REQUISICOES` |
| 431 | `CABECALHOS_EXCEDIDOS` |
| 500 | `ERRO_INTERNO` |
| 503 | `APPLE_INDISPONIVEL`, `CREDENCIAL_APPLE_INVALIDA`, `BANCO_INDISPONIVEL`, `CONFIRMACAO_PENDENTE`, `SERVICO_SOBRECARGA` |

## 4. Decisões que fecham o contrato

- **428/412/409:** `If-Match` ausente é 428; ETag vencido é 412; 409 fica para série, idempotência e edição bloqueada.
- **DELETE:** `If-Match` + `confirm_uid` do alvo; `scope=series` é a confirmação adicional da série. UID errado não apaga.
- **Recorrência v1:** criação aceita o subconjunto do ADR-004; `RDATE` e `THISANDFUTURE` são 422; leitura não promete o que a biblioteca não cumpre.
- **Lembretes 500:** é o volume do aceite (`01-spec.md` §5); a página padrão é 100 e o teto é 500, com `meta.has_more`.
- **Resposta >1 MiB:** 422 `RESULTADO_MUITO_GRANDE`, não 500; o cliente reduz a janela, e 500 ficaria como falha do servidor.
- **Auditoria:** cursor `audit_id` (único/estável). Com filtro fixo, `audit_id < cursor` não repete nem pula; linha nova fica fora das páginas seguintes; purge é a única perda. Fingerprint impede cursor de outro filtro.
- **Idempotência:** PK `(chave, token_id, rota)`; corpo canônico; órfão de crash é `status=503` + `CONFIRMACAO_PENDENTE`, nunca `failed` (não cabe em `status INTEGER`).
- **Apple:** 412→412, 404→404, 401/403→`CREDENCIAL_APPLE_INVALIDA`; escrita ambígua→`CONFIRMACAO_PENDENTE`; `APPLE_INDISPONIVEL` só quando nada foi escrito.

## 5. Pendências de código (não mudam o contrato)

| Dono | Item | Correção |
|---|---|---|
| Back | `agenda/server.py:265` | health com `scopes=("read",)`; usar `scopes=()` ou registrar em `ROTAS_SEM_ESCOPO`, porque a rota aceita qualquer token válido. |
| Back | `agenda/errors.py` | catálogo ainda tem 28 códigos e `CONFLITO_VERSAO`; incluir `EDICAO_BLOQUEADA`, `PRECONDICAO_FALHOU`, `PRECONDICAO_NECESSARIA`, `TIPO_CONTEUDO_INVALIDO`, `SERVICO_SOBRECARGA`, `CABECALHOS_EXCEDIDOS`, remover o alias `ETAG_DESATUALIZADO`, trocar o default de `Conflict` (linha 180) e ajustar mensagens. |
| QA | testes de contrato | Cobrir 428/412/409/415/431/503, DELETE com `confirm_uid`, órfão de idempotência e cursor de audit. |

**Leitura liberada:** INI-13/INI-17/INI-18 podem começar assim que o health for corrigido. **Escrita v1.1** só depois de `errors.py` e da implementação de 412/428/Apple. Nenhuma ressalva depende do usuário.

**Veredito final: congelado com ressalva.** Contrato fechado; restam duas correções de código (health e catálogo de erros), sem mudança de contrato.
