# 07 — Definição de pronto e padrão de revisão de código

Este documento define quando uma mudança pode entrar na `main` e como o Revisor
dá o veredito. Ele não substitui `06-interfaces.md` (contrato) nem
`02-seguranca.md` §8 (checklist S01–S26): **todo item "Sim" daquela tabela é
bloqueio aqui também**. Onde houver conflito, vale o mais restritivo.

Uma issue só vai para `Done` com: suíte verde, diff lido por inteiro pelo
Revisor, aviso de contrato quando aplicável, e evidência no comentário da issue.

---

## 1. Checklist de merge (roda em 2 minutos)

Rodar no commit exato do PR (`git checkout <sha>`), não no `main`.

```bash
git diff --stat origin/main...HEAD          # tamanho e escopo do diff
python3 -m pytest -q                        # ou: python3 -m unittest discover -s tests
git diff origin/main...HEAD | grep -nEi 'authorization|app_password|senha|oaa_v1_|BEGIN (RSA |EC |OPENSSH )?PRIVATE'
git diff -U0 origin/main...HEAD -- '*.py' | grep -nE 'except[^:]*:[[:space:]]*(#.*)?$|except[^:]*:[[:space:]]*pass'
```

- [ ] **Li 100% do diff**, arquivo por arquivo. Não aprovei por resumo de outro agente.
- [ ] **Suíte inteira verde** no meu checkout; nenhum teste pulado (`skip`) sem motivo escrito.
- [ ] **O teste novo prova a mudança**: removo a correção (ou troco a linha) e ele falha. Sem isso, o teste é decoração.
- [ ] **Diff dentro do escopo da issue**: arquivos tocados batem com `06` §0. Sem alteração de arquivo de outro dono.
- [ ] **Nenhum segredo** no diff, no teste, na fixture ou no `.env.example` (§7). O `grep` acima não retornou nada relevante.
- [ ] **Sem `except` vazio ou `except: pass`** engolindo erro; falha tem log, re-raise ou resposta de erro.
- [ ] **Rota nova tem `scopes` explícito** e `ROTAS_SEM_ESCOPO` continua só com `/v1/health`.
- [ ] **Escrita tem audit** (`pending` → `success`/`failed`) e **não tem retry automático** em `PUT`/`DELETE`.
- [ ] **Nenhum `verify=False`, nenhum redirect seguido com `Authorization`**, nenhum proxy de ambiente usado.
- [ ] **Nenhum SQL montado com f-string/`%`** contendo valor de entrada; só parâmetro `?`.
- [ ] **Contrato intacto** (rota, campo, código de erro, header, assinatura de `06`) — ou issue + aviso ao Arquiteto antes do merge (§6).
- [ ] **Erro não vaza**: sem corpo cru da Apple, sem traceback, sem caminho absoluto, sem `repr` de `Settings`.
- [ ] **Datas em UTC no banco/envelope**, com `tzinfo`; nenhum `datetime.now()` sem fuso.
- [ ] **Critério de aceite da issue tem evidência** colada no comentário (saída de teste ou comando).

Se qualquer caixa falhar, o veredito é **bloqueado**. Não existe "passa depois".

---

## 2. Bloqueia vs. preferência

### Bloqueia (não entra na `main`)

| # | Situação |
|---|---|
| B1 | `except` vazio/`pass` em caminho de escrita ou de rede; erro convertido em sucesso |
| B2 | Mudança de comportamento sem teste, ou teste que passa mesmo sem a correção |
| B3 | Segredo em código, teste, fixture, log, `argv`, URL ou corpo de erro |
| B4 | Rota registrada sem escopo, ou fora de `ROTAS_SEM_ESCOPO` |
| B5 | Contrato alterado sem issue e sem aviso ao Arquiteto |
| B6 | Retry automático em escrita; `verify=False`; redirect seguido com `Authorization` |
| B7 | SQL com entrada interpolada; `subprocess` com `shell=True` e entrada externa |
| B8 | Escrita sem audit, ou audit guardando token, senha ou notas completas na listagem |
| B9 | Erro expondo corpo da Apple, traceback ou credencial; `Settings.__repr__` mostrando senha |
| B10 | Migração editando arquivo já aplicado, ou sem caminho de upgrade testado |
| B11 | Teste existente alterado para "passar" sem justificativa de mudança de comportamento |
| B12 | Dependência nova sem versão fixa, ou com vulnerabilidade alta/crítica (`pip-audit`) |
| B13 | Data/hora sem fuso em campo de contrato; comparação de UTC com hora local |
| B14 | PR que mistura refatoração grande com mudança de comportamento e não cabe em 15 min de leitura (§4) |

### É preferência (anoto, não bloqueio)

- Nome de variável, função longa, comentário ausente, ordem de imports, formatação (não há linter configurado).
- `dataclass` vs. `dict` interno, mensagem de log, texto de docstring.
- Cobertura de linha, estrutura de pasta de teste, uso de `unittest` vs. `pytest`.
- Sugestão de "daria para usar X": só vira bloqueio se X for requisito de `02`/`03`/`06`.

Regra de ouro: **preferência nunca segura merge; bloqueio nunca vira "sugestão"** porque o autor tem pressa.

---

## 3. Teste mínimo por tipo de mudança

| Tipo | Mínimo exigido | Bloqueia se faltar |
|---|---|---|
| **Rota nova** | Teste de contrato: 200 no caso feliz com envelope `ok`, 401 sem token, 403 com escopo errado, um 400/422 de validação. Rota registrada com escopo. | Sim |
| **Correção de bug** | Teste que reproduz o bug: falha no commit anterior, passa neste. Nome cita o cenário. | Sim |
| **Refatoração** | Nenhum teste novo é obrigatório, mas a suíte fica verde e nenhum teste existente muda. Se precisou mudar teste, é mudança de comportamento: cai na linha acima ou em contrato. | Sim (suíte intocada) |
| **Migração de banco** | Teste de banco do zero (`init_db` → versão N) e de upgrade da versão N-1 com dado dentro. `init_db` rodando 2x devolve a mesma versão. Arquivo `NNN_*.sql` novo, nunca editar aplicado. | Sim |
| **Mudança de contrato** | Doc `04`/`06` atualizado, teste no formato novo, issue aberta e aviso ao Arquiteto registrado antes do merge. | Sim |

Padrões de segurança (S06, S08, S09, S11, S12, S19) têm teste próprio: mudança que toca token, idempotência, `If-Match`, `.ics` ou audit precisa do teste correspondente da tabela S.

> Nota: o CI hoje roda `python -m unittest discover -s tests`; o `pyproject` aponta `pytest`. Divergência conhecida, alinhar em issue própria. Enquanto isso, o TestCase de `tests/base.py` tem que rodar nos dois.

---

## 4. Como revisar em 15 minutos

1. **0–2 min — contexto.** Ler a issue e o critério de aceite. `git diff --stat`. Se os arquivos não batem com o escopo, devolver antes de ler código.
2. **2–4 min — testes primeiro.** O que eles provam? Tem caso de erro e de escopo? Se o teste não falha sem a correção, parar aqui.
3. **4–10 min — código na ordem de risco.** `router.py`/`server.py` (borda, escopo, envelope) → módulo da regra (`ics`, `recurrence`, `service`) → `repo.py`/migração → config/infra. Em cada arquivo, varrer a lista B1–B14, não ler linha por linha decorando.
4. **10–13 min — executar.** Suíte, os dois `grep` do §1, `git diff` de `requirements.txt`, `Dockerfile` e `.env.example`.
5. **13–15 min — veredito.** Escrever no formato do §5, com linha por item.

**Não vale tempo:** estilo, nome, comentário, cobertura, "prefiro assim", reescrever o código do autor, discutir arquitetura já decidida em ADR. Isso vira ressalva ou issue, não bloqueio.

Se o diff não couber em 15 min de leitura, o problema é o tamanho: devolver pedindo divisão (B14).

---

## 5. Formato do veredito

Sempre por escrito no PR/issue, nunca só no chat. Primeira linha é o veredito:

```text
Veredito: aprovado | aprovado com ressalva | bloqueado
Escopo revisado: <sha> — <n> arquivos, <n> linhas
Testes: <comando> — <resultado>

Bloqueios (impedem merge)
1. agenda/xxx.py:123 — <o que está errado, em uma frase>.
   Correção: <uma linha do que mudar>.
2. ...

Ressalvas (não impedem merge)
- agenda/yyy.py:45 — <preferência ou melhoria futura>.

Evidência de aceite: <teste/comando que prova o critério da issue>.
```

Regras: cada bloqueio tem arquivo, linha e uma linha de correção. Nunca reescrevo
o arquivo inteiro nem mando patch pronto. **Sem teste para a mudança é bloqueio**,
e eu não aprovo diff que não li por inteiro. "Aprovado com ressalva" só existe
quando nenhum item de B1–B14 está presente.

---

## 6. Regra de contrato

Mudança de rota, campo, tipo, obrigatoriedade, header ou código de erro exige,
**antes do merge**:

1. issue aberta descrevendo o de/para;
2. aviso ao Arquiteto e atualização de `04-contrato-api.md` e/ou `06-interfaces.md`;
3. teste de contrato no formato novo.

Assinatura de `06` é lei: o módulo dono propõe, o Arquiteto decide, o doc muda
antes do código. Revisor não aprova "depois eu ajusto a doc" e não negocia
contrato dentro do PR.

---

## 7. Regra de segredo

Nunca, em nenhum lugar: token, senha de app, `Authorization`, hash de token,
conteúdo de `.env`. Isso inclui código, teste, fixture, log, `argv`, `repr`,
URL, mensagem de exceção, corpo de erro e histórico do git.

- Config de teste usa canário falso (`senha-canario-123`), nunca credencial real.
- Teste que precisa de segredo lê de variável de ambiente de teste ou de mock; não de constante no arquivo.
- Log e erro mostram no máximo `token_id` e Apple ID mascarado.
- Achou segredo no diff: bloqueio imediato; se já foi commitado, avisar o Líder para revogar antes de reescrever o histórico.
