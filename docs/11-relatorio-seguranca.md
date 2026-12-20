# 11 - Relatório de aceite de segurança da v1 (INI-36)

Data: 2026-12-19. Base: `docs/02-seguranca.md` §8 e código deste checkout.

## Veredito

**Código pronto para a v1 com evidência automatizada para B1–B7; DS1 e DS5
decididas pelo usuário em 2026-12-19 (usuário dedicado `agenda`; backup
cifrado). Restam a rodada autorizada na Apple real e o deploy no servidor.**
B8 pertence à v1.1 (F5/F6) e não bloqueia esta entrega.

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
| S09 edição sem sobrescrita | Fora da v1 | F5/PATCH é v1.1 (`INI-40`); B8 bloqueia |
| S10 exclusão com atrito | Fora da v1 | F6/DELETE é v1.1 (`INI-39`); B8 bloqueia |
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
| S25 isolamento por usuário | Decidido; falta execução no host | DS1 decidida em 2026-12-19: usuário dedicado `agenda` (uid/gid 10001 no container, nunca `openbot`); criação do usuário/donos no servidor fica no deploy |
| S26 teste não toca agenda real | Coberto | Fixtures e dublês/fake CalDAV em todos os testes; nenhuma chamada de rede real |

## Riscos residuais e pendências

- **DS1 (`INI-42`)**: decidido — usuário dedicado `agenda`; falta aplicar no host no deploy.
- **DS5 (`INI-38`)**: decidido — backup cifrado; rotina `agenda.cli.backup` e restauração testada em 2026-12-19.
- **Deploy (`INI-4`, `INI-34`)**: autorizado pelo usuário; falta acesso ao servidor/credenciais para instalar Docker, subir compose, healthcheck, tag `v1.0.0` e plano de volta atrás.
- **Rodada real (`INI-33`)**: autorizada pelo usuário, limitada a leitura e criar-apagar evento de teste; não executada aqui.
- **`purge_ctx`**: continua contornável por código errado de propósito; guarda contra caminho acidental, como já aceito em `05-dados.md` §10.
- **Audit de leitura**: gravado em categoria própria (30 dias), sem conteúdo de evento; não é exposto pela API.
