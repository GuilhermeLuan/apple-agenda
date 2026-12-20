# 11 - Relatório de aceite de segurança da v1 (INI-36)

Data: 2026-12-19. Base: `docs/02-seguranca.md` §8 e código deste checkout.

## Veredito

**Código pronto para a v1.1 com evidência automatizada para B1–B8; DS1 e DS5
decididas pelo usuário em 2026-12-19 (usuário dedicado `agenda`; backup
cifrado) e aplicadas no deploy em Komodo em 2026-12-20.** A rodada real curta
da v1 foi feita em 2026-12-20 (`docs/12-regressao-v1.md`); falta apenas a
rodada real de F5/F6 e a confirmação da lista de lembretes com o alias
configurado.

## Bloqueadores B1–B7

| Bloqueador | Estado | Evidência |
|---|---|---|
| **B1 segredo** | Fechado no código | Senha lida de env/arquivo, `repr` mascara, arquivo explícito exige 600/700 (`tests/test_segredo.py`, `tests/test_config.py`); log usa `RedactionFormatter` com redaction de senha canário/token/Basic/Bearer (`tests/test_security_v1.py::RedactionTest`) |
| **B2 token** | Fechado | Token `oaa_v1_` + 43 url-safe, hash SHA-256 em BLOB, comparação em tempo constante, CLI emitir/listar/revogar (`tests/test_tokens.py`, `tests/test_config.py`) |
| **B3 escrita** | Fechado | Serializador `icalendar`, campos fechados, escape RFC 5545, parse-back antes do PUT, `If-None-Match: *` na criação, leitura de volta e confirmação (`tests/test_ics.py`, `tests/test_http_v1.py::EventosEscritaTest`, `tests/test_http_v1.py::LembretesTest`) |
| **B4 saída de rede** | Fechado | Allowlist de host Apple, TLS padrão, redirect manual sem repassar credencial a host inválido, proxy ignorado, IP público; XML recusa DOCTYPE/ENTITY e >5 MiB (`tests/test_caldav.py`, `tests/test_security_v1.py`) |
| **B5 rede local** | Fechado | Bind padrão `127.0.0.1`, Host exato (421), Origin (403), métodos fora da allowlist (405), sem CORS, limite de taxa 429 com `Retry-After`/`X-RateLimit-Remaining`, URL/cabeçalhos/corpo limitados (`tests/test_server.py`, `tests/test_security_v1.py::EndurecimentoHttpTest`) |
| **B6 auditoria** | Fechado | Escritas abrem `pending` antes da Apple e fecham na mesma linha com `success`/`failed`/`unknown`, antes/depois, retenção 90 dias, gatilhos de imutabilidade, `GET /v1/audit` com escopo `audit:read` e resumo sem notas (`tests/test_db.py`, `tests/test_repo.py`, `tests/test_http_v1.py::AuditoriaHttpTest`, `tests/test_http_v1.py::EventosEscritaTest`) |
| **B7 dependências** | Mantido | Lista fechada em `requirements.txt`, versões fixas; nenhum pacote novo de runtime foi adicionado. `pip-audit` não foi executado neste ambiente (sem rede/ferramenta); o CI já o executa em `.github/workflows/publish.yml` |

## Checklist S01–S26

| ID | Estado | Evidência / observação |
|---|---|---|
| S01 bind loopback | Evidência de código + config | `agenda/config.py` recusa host fora de `127.0.0.1`/`localhost`; `docker-compose.yml` usa `network_mode: host`; falta `ss -ltnp` no servidor real (deploy pendente) |
| S02 permissão do segredo | Coberto | `tests/test_segredo.py`, `tests/test_config.py` |
| S03 segredo fora do repo | Coberto por ausência de canário | Revisão/grep sem segredo real; `.env.example` sem senha |
| S04 segredo fora de log/resposta | Coberto | `tests/test_security_v1.py::RedactionTest`; respostas de erro usam catálogo fixo |
| S05 token só hash | Coberto | `tests/test_tokens.py`; `RedactionTest` procura token em claro nos arquivos do banco |
| S06 auth obrigatória | Coberto | `tests/test_http_v1.py::SaudeAuthTest`; 401 igual para ausente/inválido/expirado/revogado |
| S07 escopo e isolamento | Coberto | `tests/test_http_v1.py::CalendariosTest`, `tests/test_http_v1.py::EventosLeituraTest`, `tests/test_security_v1.py::EscopoCentralTest` |
| S08 criação idempotente | Coberto | `tests/test_http_v1.py::EventosEscritaTest`, `tests/test_security_v1.py::IdempotenciaHttpTest` (replay, conflito, concorrência, órfão) |
| S09 edição sem sobrescrita | Coberto (v1.1) | `tests/test_http_v11.py::EventosPatchTest` (428/412, título parcial preservando o resto, `X-` preservado, `SEQUENCE`/`LAST-MODIFIED`, escopo recurrence/series, convidados/anexo 409, UID/calendário imutáveis 400) |
| S10 exclusão com atrito | Coberto (v1.1) | `tests/test_http_v11.py::EventosDeleteTest` (flag desligada 403, `If-Match` 428/412, `confirm_uid` 400, status code 409, série/ocorrência, lote 405, limite 10/min burst 2, audit antes sem `depois`) |
| S11 injeção no `.ics` | Coberto | `tests/test_ics.py`, `tests/test_http_v1.py::EventosEscritaTest` (título/notas com caracteres e roundtrip) |
| S12 limites de entrada | Coberto | `tests/test_server.py`, `tests/test_security_v1.py::EndurecimentoHttpTest` (413/431/415/400, JSON duplicado/surrogate/UTF-8) |
| S13 alias/UID não escapam | Coberto | roteador rejeita `..`/URL absoluta; ids malformados viram 400/404; `tests/test_server.py`, `tests/test_http_v1.py::EventosLeituraTest` |
| S14 redirect/SSRF | Coberto | `tests/test_caldav.py` (redirect fora, proxy ignorado, timeout, 401) |
| S15 TLS verificado | Coberto | `agenda/caldav.py` usa `ssl.create_default_context()`; sem `verify=False` |
| S16 navegador bloqueado | Coberto | `tests/test_security_v1.py::EndurecimentoHttpTest` (Host/Origin/405/sem CORS) |
| S17 limite de taxa/concorrência | Parcial | Token bucket em memória + semáforo/fila em `agenda/caldav.py`; teste de 429 em `tests/test_security_v1.py`; concorrência máxima 2 não tem teste de carga dedicado |
| S18 timeout/circuito | Parcial | Retry só em leitura, escrita sem retry, timeout e mapeamento em `caldav.py`; teste de circuito aberto não foi adicionado |
| S19 audit de escrita | Coberto | `tests/test_http_v1.py::EventosEscritaTest`, `tests/test_http_v1.py::LembretesTest`, `tests/test_repo.py` |
| S20 audit consultável/imutável | Coberto | `tests/test_db.py`, `tests/test_repo.py`, `tests/test_http_v1.py::AuditoriaHttpTest` |
| S21 log sem PII | Coberto no código | Log operacional não recebe título/nota/local; `RedactionTest`; Apple ID não é logado |
| S22 dependências | Pendente de execução | `pip-audit` não rodou neste ambiente; CI configurado para falhar em vulnerabilidade |
| S23 backup protegido | Fechado | DS5 decidida em 2026-12-19: backup cifrado (AES-256-CBC/PBKDF2) com chave 600 fora do backup; `tests/test_backup_crypto.py` prova que o arquivo não expõe SQLite/dado pessoal, restaura com `quick_check` e preserva modo 600 |
| S24 rotação/revogação | Coberto | `tests/test_tokens.py`; rotação da senha real depende do deploy |
| S25 isolamento por usuário | Aplicado no deploy | DS1 decidida em 2026-12-19: usuário dedicado `agenda` (uid/gid 10001 no container, nunca `openbot`); `data/` e `logs/` do host no stack do Komodo estão com dono `10001:10001` |
| S26 teste não toca agenda real | Coberto | Fixtures e dublês/fake CalDAV em todos os testes; nenhuma chamada de rede real |

## B8 — controles de F5/F6 (v1.1)

| Controle | Evidência |
|---|---|
| `If-Match` obrigatório e ETag preservado | `tests/test_http_v11.py::EventosPatchTest::test_patch_exige_if_match_e_etag_atual`, `...::EventosDeleteTest::test_delete_atrito_sem_if_match_confirm_escopo`, `test_delete_apple_412_pendente_e_404` |
| Preservar propriedades desconhecidas e não corromper overrides | `tests/test_ics.py` + `EventosPatchTest::test_patch_so_titulo_preserva_resto_e_audita`, `test_patch_recorrente_scope_e_series_preserva_override`, `test_patch_ocorrencia_primeira_da_serie` |
| Bloquear convidados/anexo e mudança de UID/calendário | `EventosPatchTest::test_patch_bloqueia_convidados_e_anexo`, `test_patch_validacoes_imutaveis_e_escopo`, `EventosDeleteTest::test_delete_bloqueia_convidados_e_anexo` |
| Exclusão desligada por padrão, confirmação do UID e escopo de série | `DeleteDesligadoTest`, `EventosDeleteTest::test_delete_atrito_sem_if_match_confirm_escopo`, `test_delete_series_apaga_mestre_e_overrides` |
| Snapshot completo no audit antes da exclusão | `EventosDeleteTest::test_delete_unico_200_audita_e_some`, `test_delete_series_apaga_mestre_e_overrides` |
| Escrita sem retry automático e ambígua vira `CONFIRMACAO_PENDENTE` | `EventosPatchTest::test_patch_apple_412_pendente_e_indisponivel`, `EventosDeleteTest::test_delete_apple_412_pendente_e_404` |

## Riscos residuais e pendências

- **DS1 (`INI-42`)**: decidido e aplicado no deploy — usuário dedicado `agenda`; `data/` e `logs/` do host são do `10001:10001`.
- **DS5 (`INI-38`)**: decidido — backup cifrado; rotina `agenda.cli.backup` e restauração testada em 2026-12-19.
- **Deploy (`INI-4`, `INI-34`)**: v1.0.0 publicada e rodando no `init01` via Komodo desde 2026-12-20, com OpenBot acessando a API; plano de volta atrás em `docs/09-operacao.md`.
- **Rodada real (`INI-33`)**: rodada curta da v1 feita em 2026-12-20 (`docs/12-regressao-v1.md`); F7/F9 reais e F5/F6 reais ainda dependem de rodada autorizada com o alias/lista configurados.
- **`purge_ctx`**: continua contornável por código errado de propósito; guarda contra caminho acidental, como já aceito em `05-dados.md` §10.
- **Audit de leitura**: gravado em categoria própria (30 dias), sem conteúdo de evento; não é exposta pela API.
