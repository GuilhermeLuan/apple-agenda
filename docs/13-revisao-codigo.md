# 13 - Gate de revisão de código da v1 (INI-30)

Data: 2026-12-19. Escopo: código da v1 (`agenda/`, `tests/`, docs de
fechamento) contra `docs/04-contrato-api.md`, `docs/06-interfaces.md` e
`docs/07-definicao-de-pronto.md`.

## Veredito

**Aprovado com ressalvas de operação (não de código).** Nenhum bloqueio B1–B14
aberto no código; os itens que dependem do usuário/servidor continuam fora
desta revisão: DS1, DS5, deploy (`INI-4`/`INI-34`) e rodada real (`INI-33`).

## Checklist B1–B14

| # | Situação | Verificação |
|---|---|---|
| B1 `except` vazio/pass | OK | Falhas de log/auditoria usam `log.exception`/`log.warning`; nenhum `except: pass` silencioso em escrita/rede |
| B2 comportamento sem teste | OK | Cada rota nova tem sucesso/falha em `tests/test_http_v1.py`/`test_security_v1.py`; recorrência sem `xfail` |
| B3 segredo | OK | `RedactionTest` (canário em log/banco/resposta), `Settings.__repr__`, arquivo 600/700 |
| B4 rota sem escopo | OK | `Router.add` recusa rota fora de `ROTAS_SEM_ESCOPO`; health é a única sem escopo explícito (mas ainda exige token) |
| B5 contrato alterado sem issue | OK | Rotas/campos/códigos seguem `04` congelado; divergências de issues antigas (INI-22 sem `If-Match`, INI-26 sem `alarms`/`duration`) resolvidas pelo `08` |
| B6 retry de escrita/verify/redirect | OK | `caldav._pedir` só repete leitura; PUT/DELETE uma tentativa; TLS padrão; redirect validado |
| B7 SQL interpolado | OK | Valores sempre por `?`; `IN` monta apenas marcas `?` |
| B8 escrita sem audit / notas na listagem | OK | Escritas abrem `pending` e fecham na mesma linha; `GET /v1/audit` monta só `title/start/end` |
| B9 erro vazando corpo Apple/traceback | OK | `test_500_sem_vazar_traceback`, `test_401_vira_credencial_invalida_sem_ecoo`; `server` filtra `details` fora da allowlist do `04 §1.1` |
| B10 migração | OK | Migração 002 nova (não edita a 001); `init_db` do zero e upgrade testados; `test_migracao_quebrada_nao_grava_versao` ajustado para a 003 sintética |
| B11 teste alterado para passar | OK | Testes existentes só ajustados quando o contrato congelado mudou comportamento (write 5xx→`CONFIRMACAO_PENDENTE`, auth obrigatória no health, versão 2 do schema, permissão 600 nos arquivos de config) |
| B12 dependência nova | OK | Nenhum pacote novo em `requirements.txt` |
| B13 data sem fuso | OK | UTC no banco/envelope; `tzinfo` obrigatório nas entradas de data/hora; testes de DST/fuso |
| B14 diff grande demais | Ressalva | Entrega v1 concentrada neste fechamento; próximo ciclo (v1.1) deve voltar a PRs pequenos |

## Defeitos encontrados e corrigidos na revisão

1. **PK de idempotência sem rota** — a 001 tinha `(chave, token_id)`; o
   contrato exige `(chave, token_id, rota)`. Corrigido com migração 002.
2. **JSON com surrogate** (`"\ud800"`) derrubava o hash canônico com 500;
   validação agora recusa unicode inválido com 400 `REQUISICAO_INVALIDA`.
3. **`details` fora da forma fixa** do `04 §1.1` (ex.: FUSO_INVALIDO com
   chaves internas) — servidor filtra detalhes por allowlist e `RECORRENCIA_NAO_SUPORTADA`
   passou a usar `forma: RDATE/THISANDFUTURE`.
4. **Parse-back comparava RRULE por string**; `icalendar` reordena chaves.
   Comparação passou a ser semântica (`vRecur`), preservando a regra original
   na resposta de criação.
5. **Calendário recém-sincronizado parecia cache quente**; agora nasce com
   carimbo vencido para a primeira listagem sincronizar recursos.
6. **Health chamava Apple no startup de teste**; thread ativa espera o
   shutdown rápido e o endpoint sempre lê apenas o último estado em cache.
7. **Erro de fechamento de auditoria por sentinel distinto** entre
   `services` e `repo`; corrigido com repasse condicional de campos.
8. **Auth ausente no health e rotas**; middleware central autentica todas as
   rotas, aplica escopo, rate limit e Content-Type.

## Verificações executadas

- `pytest -q` completo verde, duas vezes.
- `git diff` sem canário/senha real; `.env.example` sem valor de segredo.
- `grep -nEi 'verify=False|except *:|except.*pass' agenda/` sem ocorrências
  relevantes.
- Nenhum `datetime.now()` sem fuso em campo de contrato (restam apenas usos
  internos de relógio com `timezone.utc`).
