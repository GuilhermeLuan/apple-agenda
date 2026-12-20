# 02 - Segurança

Base: `00-contexto.md` e `01-spec.md`. Requisitos normativos da v1 e das funções F5/F6 (v1.1). "Deve" é obrigatório para liberar; "recomendado" é melhoria.

**Resumo:** a senha de app é o ativo mais poderoso do projeto. O token por agente só limita dano de verdade se o serviço estiver isolado em outro usuário do sistema e a senha nunca sair do processo.

## 0. Bloqueadores da liberação

Sem os itens abaixo, a v1 não sai:

- **B1, segredo:** senha de app em arquivo 600 fora do projeto, ausente de log, resposta, histórico, argv e backup sem proteção.
- **B2, token:** token aleatório de 256 bits, guardado só como hash, com escopo por agente e revogação imediata.
- **B3, escrita:** `.ics` gerado por serializador com escape, campos fechados, `If-Match` em edição e parse-back antes do `PUT`.
- **B4, saída de rede:** redirect do shard só para domínio da Apple, TLS verificado, `Authorization` removido em redirect e proxy de ambiente ignorado.
- **B5, rede local:** bind em `127.0.0.1`, validação de `Host`, rejeição de `Origin`, sem CORS, limite de taxa e timeouts.
- **B6, auditoria:** toda escrita com antes/depois, acesso restrito, retenção de 90 dias e sem segredo no registro.
- **B7, dependências (revisado em 11/12/2026):** a v1 usa 6 pacotes, todos pinados e auditados, porque a stack trocou "stdlib pura" por bibliotecas de calendário (ver `03-arquitetura.md`, seção 3). Lista fechada: `icalendar==7.3.3` (BSD-2-Clause), `python-dateutil==4.0.0` (BSD-3-Clause), `recurring-ical-events==3.10.3` (LGPL-3.0-or-later), `x-wr-timezone==3.0.0` (LGPL-3.0-or-later, transitivo), `tzdata` e `typing-extensions` (PSF-2.0, transitivos). Auditoria de 11/12/2026: nenhuma vulnerabilidade conhecida nessas versões (consulta OSV); o único aviso do `icalendar`, GHSA-cv84-9p8j-fj68 / PYSEC-2026-3851 (complexidade algorítmica em igualdade), foi corrigido na 7.1.3, e a versão fixada é superior. Regras: `requirements.lock` com hash, instalação só de `pypi.org`, nova auditoria (`pip-audit`) antes de qualquer atualização, e pacote novo fora desta lista exige aceite explícito. Licença: os dois pacotes LGPL são importados como módulos separados em `.venv` (sem copiar código para dentro do projeto) e a licença acompanha a distribuição; se a API virar produto fechado distribuído a terceiros, revisar com jurídico.
- **B8, F5/F6:** edição e exclusão só liberam depois dos controles da seção 3.3. F6 é v1.1.

**Decisão DS1:** se o serviço rodar com o mesmo usuário Unix dos agentes, o risco R-01 precisa de aceite escrito. Sem isso, DS1 é bloqueador.

## 1. Ativos e fronteira de confiança

### 1.1 Ativos

| Ativo | O que é | Onde fica | Se vazar |
|---|---|---|---|
| Senha de app + Apple ID | Credencial que autentica a conta em CalDAV, CardDAV e IMAP | Arquivo 600 do serviço, fora do projeto; memória do processo | Acesso à conta Apple inteira, não só à agenda |
| Dados de agenda | 4 calendários e 1 lista, cerca de 100 eventos | iCloud; cache em memória; snapshots no audit | Exposição de rotina, saúde, religião, relações |
| Tokens | Credencial de cada agente, com escopo | Hash no SQLite; original em arquivo 600 ou cofre do agente | Leitura ou escrita conforme o escopo; se for token de operador, também o audit |
| Log de auditoria | Quem escreveu o quê, antes e depois | SQLite 600 | Exposição de dados pessoais e de padrões de uso |
| Configuração | Apple ID, shard, aliases e URLs | Arquivo 600 | Reconhecimento e direcionamento de ataque |
| Código e dependências | Serviço que segura a senha | Repositório do serviço | Se alterado, compromete tudo acima |

### 1.2 Fronteira de confiança

```
Agente A (token A) ---+
Agente B (token B) ---+-- HTTP 127.0.0.1 --> Servico (segredo Apple)
Operador (token OP) --+                        |
                                               +-- HTTPS + Basic --> iCloud CalDAV
                                               +-- SQLite 600 (hashes, auditoria)
                                               +-- arquivo de segredo 600

Qualquer processo local --> 127.0.0.1 (loopback nao autentica)
Navegador de site malicioso --> bloqueado por Host, Origin e token
```

Zonas:

- **Serviço:** confiável. É o único que lê a senha de app e fala com a Apple.
- **Agentes:** semi-confiáveis. Podem ter bug, alucinar ou serem induzidos por texto de evento. O token e a auditoria limitam o dano, mas não sobrevivem a código malicioso rodando no mesmo usuário.
- **Sistema operacional:** o loopback é alcançável por qualquer processo local. Se o serviço e os agentes usam o mesmo usuário Unix, não existe fronteira real de sistema (R-01).
- **Apple:** externo. TLS protege o transporte, mas os dados saem do servidor e a retenção, a disponibilidade e o limite de uso são da Apple.
- **Navegador:** não é cliente da API. Requisição com `Origin` é rejeitada, então um site aberto por um agente não consegue chamar o serviço.

A premissa do `01-spec` é que os agentes são confiáveis. Esta especificação trata a premissa como otimista: o token reduz dano de agente honesto ou com bug, não de agente comprometido no mesmo usuário (R-01).

## 2. Modelo de ameaça

| ID | Ameaça | Como aconteceria | Impacto | Controle | Risco | Bloqueia v1? |
|---|---|---|---|---|---|---|
| A01 | Vazamento da senha de app | Log de debug, traceback, backup, cópia do arquivo, argv/ambiente, resposta de erro | Acesso à conta Apple inteira: calendário, contatos (CardDAV) e e-mail (IMAP) | Arquivo 600 fora do repo; nunca em log, argv ou ambiente; redaction; backup exclui ou cifra; falha fechada; rotação no incidente | Crítico | Sim |
| A02 | Agente lê calendário fora do escopo | Token amplo, troca de alias ou UID, listagem sem filtro, IDOR | Privacidade de calendários pessoal, trabalho, faculdade e estudos; vazamento para outro agente | Default deny; escopo por recurso, alias e ação; listagem filtrada; 403/404; registro de leitura; token por agente | Alto | Sim |
| A03 | Escrita indevida ou sobrescrita | `PUT` sem ETag, retry duplicado, edição parcial concorrente, evento com convidados alterado | Perda de dados, duplicata, convite ou cancelamento enviado sem intenção | `If-Match` obrigatório (428/412); `If-None-Match` na criação; `Idempotency-Key`; sem lote; preservar propriedades desconhecidas; bloquear evento com convidados; audit antes/depois | Alto | Sim |
| A04 | Exclusão destrutiva | Token com delete, engano, série inteira, exclusão em lote, UID errado | Perda irreversível, pois CalDAV não tem lixeira | Escopo delete separado; confirmação explícita do UID; `If-Match`; sem exclusão em lote; recorrência exige escopo; snapshot no audit; F6 é v1.1 | Crítico | Sim, antes de F6 |
| A05 | Injeção em texto que volta ao `.ics` | Título ou notas com CRLF, `;`, `,`, `\`, `BEGIN:VEVENT`, `ATTENDEE:` | Quebra do `.ics`, propriedade forjada, convite ou anexo inesperado, corrupção do evento | Escape RFC 5545 na ordem certa; nenhum CR/LF cru; UID gerado no servidor; campos fechados; sem ATTENDEE, ORGANIZER ou ATTACH na v1; parse-back antes do `PUT` | Alto | Sim |
| A06 | SSRF ou DNS rebinding pelo redirect do shard | Redirect para host arbitrário, DNS envenenado, proxy de ambiente, `Authorization` reenviado | Senha de app enviada a atacante; acesso a serviço interno | Allowlist `caldav.icloud.com` e shard no padrão `pNN-caldav.icloud.com`; HTTPS na 443; máximo de 3 redirects; sem `Authorization` em redirect; IP público; sem proxy; TLS verificado | Crítico | Sim |
| A07 | Token em histórico de shell ou arquivo do projeto | `curl` com header literal, `.env` commitado, print em log de agente, exemplo em documentação | Uso do escopo por outro agente ou pessoa; se for token de operador, acesso ao audit | Token só em arquivo 600 ou cofre; cliente lê de arquivo (`curl --config` ou wrapper), sem token no argv; nunca em URL; scanner de segredo; prefixo identificável; rotação | Alto | Sim |
| A08 | Força bruta em token | Loop local, token curto, comparação com tempo variável | Acesso indevido, ruído e DoS | 256 bits de entropia; hash; limite de taxa; 401 genérico; comparação em tempo constante; log; não bloquear token válido por tentativa alheia | Baixo | Não, mas o controle é obrigatório |
| A09 | DoS local por consulta pesada | Full sync repetido, muitas conexões, payload grande, Apple lenta | Serviço indisponível, throttling ou bloqueio da conta Apple | Limite por token; semáforo global; cache por ctag; timeouts; circuit breaker; limite de payload; 503 | Médio | Sim, limites básicos |
| A10 | Log com dado pessoal (LGPD) | Logar título, notas ou local; audit sem retenção; acesso amplo; backup | Exposição de rotina, saúde, religião; obrigação de proteção de dados | Minimização; audit de 90 dias; arquivo 600; notas só no snapshot restrito; sem PII em log operacional; purge; acesso por `audit:read` | Médio | Sim |
| A11 | Dependência vulnerável | Biblioteca com CVE, parser XML, TLS antigo | Execução remota, DoS ou vazamento | v1 só com stdlib; se instalar algo, pin e `pip-audit`; Python e OpenSSL atualizados; parser XML restrito | Médio | Não na v1, condição se houver dependência |
| A12 | CSRF ou DNS rebinding pelo navegador | Agente abre site malicioso que chama `127.0.0.1`; cookie; CORS aberto | Escrita ou leitura indevida | Só `Bearer`, sem cookie; `Host` em allowlist; `Origin` rejeitado; sem CORS; `OPTIONS` 405 | Médio | Sim |
| A13 | Conteúdo de evento induz o agente a agir | Convite ou nota com instrução para ignorar regras, enviar dados ou apagar evento | Ação não autorizada do agente, vazamento | API entrega texto como dado; consumidor trata como não confiável; sem ação automática; auditoria e escopo limitam | Médio | Não, é controle do consumidor |
| A14 | Processo local lê segredo, banco ou token de outro agente | Mesmo usuário Unix; `/proc`; arquivos 600; ptrace; agente comprometido | Quebra total do escopo; acesso à conta Apple | Usuário dedicado para o serviço; tokens em cofre ou arquivo por agente; se não der, risco aceito e registrado | Crítico | Decisão DS1 |

Leitura da tabela: A01, A04, A06 e A14 são as cadeias que podem terminar em acesso à conta inteira. A02, A03 e A05 são as mais prováveis no uso diário.

### 2.1 O que bloqueia a entrega

- **B1 a B7** valem para a v1. Falha em qualquer um impede a liberação.
- **B8** vale antes de habilitar F5 e F6, que são v1.1.
- **DS1** é decisão do usuário. Se recusada, o aceite do R-01 deve ser registrado por escrito; sem aceite, a v1 não libera.

## 3. Autenticação e autorização

### 3.1 Token

| Item | Regra |
|---|---|
| Formato | `oaa_v1_` seguido de 43 caracteres `[A-Za-z0-9_-]`, de 32 bytes aleatórios (`secrets.token_urlsafe(32)`). Total de 50 caracteres. Prefixo visível: os 12 primeiros |
| Entropia | No mínimo 256 bits. Nunca sequencial, derivado de nome de agente ou de data |
| Emissão | CLI local, executada pelo usuário ou operador como o usuário do serviço. Não existe endpoint HTTP para criar token na v1 |
| Armazenamento | `token_id` UUID, `token_hash` SHA-256 (ou HMAC-SHA-256 com pepper separado), prefixo, agente, escopos, `created_at`, `expires_at`, `revoked_at`, `last_used_at`. Nunca o token em texto |
| Transporte | Cabeçalho `Authorization: Bearer <token>`. Nunca em query string, cookie, URL ou corpo |
| Validade | 90 dias por padrão, máximo de 180. Renovação por rotação, não por extensão silenciosa |
| Revogação | Imediata, por `revoked_at` ou remoção da linha. Consulta ao banco a cada requisição; se houver cache, no máximo 30 s e invalidação na revogação |
| Erros | 401 sem detalhe para token ausente, inválido, expirado ou revogado. 403 para ação sem escopo. 404 para alias ou UID inexistente |
| Uso | Um token por agente. Token compartilhado apaga a identidade na auditoria e deve ser evitado |
| Entrega | Exibido uma única vez. Salvar direto em arquivo 600 ou cofre com ACL por agente; nunca colar em chat, prompt ou issue |

Por que SHA-256 e não bcrypt: o token tem 256 bits aleatórios, então não existe dicionário viável. Um hash lento só encarece cada requisição. O pepper em HMAC é defesa extra para o caso de o banco vazar sem o arquivo de segredo.

Exemplos de cliente usam `curl --config` ou um wrapper que lê o token do arquivo. `-H` com o token literal expõe o valor no argv e no histórico; não usar.

Não há usuário e senha de aplicação. O token é a única credencial do agente, e a identidade usada no audit vem do token, nunca de um cabeçalho `X-Agent` que o cliente possa forjar.

### 3.2 Escopos

Formato: `<recurso>:<alias>:<ação>`.

- Recurso: `events` ou `reminders`.
- Alias: `pessoal`, `trabalho`, `faculdade`, `estudos`, `lembretes`, nomes canônicos fixos; o mapa fechado em configuração (`AGENDA_ALIAS_<ALIAS>`) só diz qual nome exibido do calendário/lista do iCloud cada alias representa.
- Ação: `read`, `create`, `update` ou `delete`.
- `audit:read` é escopo separado, só para o token de operador.

| Token de exemplo | Permite |
|---|---|
| `events:pessoal:read` | Ler o calendário Pessoal |
| `events:trabalho:create` | Criar no Trabalho, sem ler os demais |
| `events:faculdade:update` | Editar no Faculdade, sem apagar |
| `events:estudos:delete` | Apagar no Estudos, com confirmação e ETag |
| `reminders:lembretes:create` | Criar lembrete na lista Lembretes |
| `audit:read` | Consultar o log de auditoria, somente leitura |

Regras:

- **Default deny:** token sem escopo não faz nada. Não existe `*` nem escopo global na v1; o CLI pode expandir um preset para todos os aliases (`--todos`), mas grava os escopos concretos, sem curinga.
- **Presets:** leitura (todos os `read` escolhidos), escrita (`read` + `create` + `update`, sem delete) e exclusão (`delete` + `read`, porque apagar exige ETag). O preset de escrita não inclui delete. O CLI `emitir` aceita `--preset` com `--alias`/`--todos`; `--escopo` continua disponível.
- **Listagem F1:** retorna apenas os aliases que o token pode ler. Não revela os demais.
- **Ação sem escopo:** 403, inclusive para token só de leitura que tenta criar, editar ou apagar (F12).
- **Alias fora do escopo:** 403. Alias inexistente: 404. Os nomes de alias são fixos e conhecidos, então não há segredo a esconder.
- **Audit:** só `audit:read`. Nenhum agente comum recebe esse escopo sem decisão explícita do usuário.

### 3.3 Operações e atritos

| Operação | Escopo | Exigência extra | Erros |
|---|---|---|---|
| F1 listar calendários | Qualquer `read` | Filtra aliases permitidos | 401 |
| F2 e F3 ler agenda ou evento | `read` do alias | Período de até 90 dias | 400, 403, 404 |
| F4 criar evento | `create` | `Idempotency-Key`; UID novo; `If-None-Match: *` | 409, 412, 422 |
| F5 editar ou mover | `update` | `If-Match`; preservar propriedades desconhecidas; bloquear convidados; não mudar UID nem calendário | 409, 412, 422, 428 |
| F6 apagar | `delete` + `read` | `If-Match`, confirmação do UID no corpo (`confirm_uid`) e escopo de recorrência; `scope=series` é a confirmação adicional da série; sem lote | 400, 403, 409, 412, 428 |
| F7 criar lembrete | `reminders:...:create` | `Idempotency-Key` | 409, 422 |
| F9 concluir lembrete | `reminders:...:update` | Idempotente; repetição devolve o mesmo resultado | 403, 404 |
| F11 consultar audit | `audit:read` | Até 90 dias; somente leitura; resumo, sem notas completas | 400, 403 |
| F10 saúde | Qualquer token válido | Status em cache; não chama a Apple a cada requisição | 401, 503 |
| Emitir ou revogar token | CLI local | Usuário do serviço; registro no audit | n/a |

**Apagar exige a mais, além do escopo:**

1. Escopo `delete` explícito, que não é herdado de `update`, e `read` no mesmo alias, porque ETag e confirmação exigem leitura.
2. `If-Match` com o ETag da leitura mais recente.
3. Confirmação do UID no corpo (`confirm_uid`); ausente ou diferente, 400.
4. Um evento por chamada. Não existe endpoint de lote, filtro ou "apagar tudo".
5. Recorrência: `scope=occurrence` ou `scope=series` explícito; sem isso, 409. Série inteira exige confirmação adicional.
6. Evento com `ATTENDEE` ou `ORGANIZER` é bloqueado com 409 para não disparar cancelamento a convidados.
7. Snapshot completo do evento no audit antes da exclusão; a resposta devolve o conteúdo removido (F6).
8. Limite de taxa menor, de 10 exclusões por minuto por token.
9. F6 é v1.1 e fica **desligada por padrão** (`AGENDA_ALLOW_DELETE=false`); com a flag desligada a rota responde 403 sem tocar na Apple. Só ligue com token de exclusão dedicado e decisão DS4 registrada. Os controles de B8 estão implementados e cobertos por teste (`tests/test_http_v11.py`).

**Editar exige:**

- `If-Match` obrigatório. Sem cabeçalho, 428. ETag velho, 412.
- Preservar propriedades que o serviço não entende. Se não conseguir preservar, 409 em vez de sobrescrever.
- Não alterar UID nem mover entre calendários. Mover é criar no destino e apagar na origem, com dois registros de audit.
- Aceitar só o subconjunto do ADR-004 (`FREQ`, `INTERVAL`, `COUNT`/`UNTIL`, `BYDAY`) e recusar `RDATE` e `RANGE=THISANDFUTURE` com 422. Edição de série só na v1.1, com `scope` explícito.
- Incrementar `SEQUENCE` e atualizar `LAST-MODIFIED` sem perder o histórico do evento.

### 3.4 Rotação e revogação

1. Emitir um token novo com os mesmos escopos e validade de 90 dias.
2. Instalar no agente, em arquivo 600 ou cofre, e testar uma leitura.
3. Revogar o token antigo. A sobreposição máxima é de 24 horas.
4. Confirmar que o token antigo recebe 401.
5. Registrar no audit: `token_id`, agente, escopos e motivo, nunca o token.
6. Revogar na hora em caso de arquivo perdido, agente desligado, mudança de escopo, suspeita de abuso ou incidente de prompt injection.

A senha de app tem rotação separada: revogar no Apple ID, criar outra, atualizar o arquivo, reiniciar e verificar a saúde. Os tokens dos agentes não mudam nessa rotação.

Revogação vale para novas requisições. Uma requisição já em curso pode terminar; para reduzir a janela, revalidar o token imediatamente antes de `PUT` ou `DELETE`.

## 4. Segredos

### 4.1 Onde a senha mora

| Item | Regra |
|---|---|
| Senha de app e Apple ID | Arquivo `/etc/api-apple-agenda/apple.env`, dono `appleagenda:appleagenda`, modo 600, diretório 700. Fora do projeto e do repositório |
| Pepper de token, se HMAC | `/etc/api-apple-agenda/token.pepper`, modo 600. Separado do banco; se perder, todos os tokens são invalidados |
| Banco SQLite | `/var/lib/api-apple-agenda/state.db`, modo 600, diretório 700. WAL e SHM também 600, garantidos por `umask 077` |
| Configuração | `/etc/api-apple-agenda/config.json`, modo 600. Aliases, shard e URLs; sem credenciais |
| Código | Somente leitura para o usuário do serviço. Não contém segredo |

Regras de manuseio:

- **Leitura única no startup:** carregar em memória, sem exportar para ambiente e sem passar por argumento de linha de comando.
- **Falha fechada:** se o arquivo tiver permissão de grupo ou de outros, o serviço recusa iniciar. A mensagem de erro cita o caminho, nunca o conteúdo.
- **Sem debug:** modo de depuração desligado, sem dump de memória e sem core dump (`LimitCore=0`). Traceback nunca vai para o cliente.
- **Systemd, se disponível:** usuário dedicado, `NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`, `ReadWritePaths` só no diretório do banco, `UMask=0077` e `RestrictAddressFamilies=AF_INET`. `LoadCredential` é preferível a `EnvironmentFile`; ambiente é legível pelo mesmo usuário.
- **Backup:** excluir o arquivo da senha e o pepper, ou cifrar o backup inteiro. O banco de auditoria também contém dados pessoais e precisa da mesma proteção.
- **Apple ID:** é dado pessoal. Mascarar em log operacional, por exemplo `g***@example.com`; nunca devolver em resposta.

### 4.2 O que nunca pode aparecer

| Dado | Regra de exposição |
|---|---|
| Senha de app | Nunca em log de aplicação, acesso ou erro; resposta da API; audit; repositório; documentação; chat ou prompt; histórico de shell; argv; ambiente; backup sem cifra; métricas |
| Token completo | Nunca nos mesmos lugares, mais URL, query string, cookie, armazenamento de navegador, ticket ou print de CI |
| Cabeçalho `Authorization` ou `Basic` | Nunca em log de acesso ou de erro; mensagem de exceção |
| Apple ID completo | Nunca em log operacional, resposta de erro ou audit consultável |
| Título do evento | Não em log operacional; permitido no audit e no resumo F11, porque identifica a escrita |
| Notas e local do evento | Não em log operacional; no audit só no snapshot restrito; a consulta F11 não devolve |
| XML ou HTML cru da Apple | Resposta da API; log. A resposta é mapeada para JSON e o corpo de erro da Apple é descartado |
| Traceback e caminho interno | Resposta ao cliente |
| Banco, senha ou token | Repositório, backup sem cifra, pasta compartilhada ou mensagem para outro agente |

Se um segredo for encontrado no código, apontar arquivo e linha, nunca repetir o valor, revogar e rotacionar antes de continuar.

### 4.3 Redaction e erros

- **Log por allowlist:** registrar só campos conhecidos e seguros. Blocklist de palavras é frágil; allowlist é o padrão.
- **Redaction central:** antes de qualquer log, substituir `password`, `authorization`, `token`, `secret` e `cookie` por `[REDACTED]`. Reconhecer também os padrões `oaa_v1_[A-Za-z0-9_-]+` e `Basic [A-Za-z0-9+/=]+`.
- **Erro padronizado:** `{"error":{"code":"...","message":"...","request_id":"..."}}`, em pt-BR, sem corpo da Apple e sem stack.
- **Apple 401:** responder 503 com "credencial da Apple recusada", marcar saúde degradada, alertar e não repetir automaticamente. Repetir 401 pode bloquear a conta.
- **Apple 403 ou 429:** backoff e 503; não insistir.
- **500:** mensagem genérica e `request_id`; detalhe só no log interno.
- **Teste de canário:** usar uma senha falsa com marcador único e provar que ela não aparece em log, resposta, audit ou backup.

## 5. Validação de entrada e saída

### 5.1 Limites e campos

| Item | Regra |
|---|---|
| Corpo da requisição | Até 64 KiB. Acima, 413, sem ler o restante |
| Resposta | Até 1 MiB. Acima, 422 `RESULTADO_MUITO_GRANDE` e pedir janela menor; nunca truncar. 500 fica para falha inesperada. |
| Cabeçalhos | Até 8 KiB no total e 50 campos. Acima, 431 |
| URL e query | Até 2 KiB; query com parâmetros em allowlist |
| JSON | UTF-8 válido, profundidade máxima de 5, sem chave duplicada, sem campo desconhecido, sem coerção de tipo. JSON malformado/UTF-8 inválido: 400 `REQUISICAO_INVALIDA`; campo desconhecido ou valor inválido: 400 `VALIDACAO_FALHOU`; fuso inválido: 422 `FUSO_INVALIDO`. |
| Content-Type | `application/json` nas escritas. Outro tipo, 415 |
| Métodos | Allowlist por rota. `GET` não tem corpo; `TRACE`, `OPTIONS` e métodos desconhecidos recebem 405 |
| Transferência | `Content-Length` obrigatório; rejeitar `Transfer-Encoding` ou a combinação dos dois com 400; fechar a conexão |
| Alias de calendário | `^[a-z0-9][a-z0-9_-]{0,31}$` e presente na configuração fechada. Fora disso, 404 |
| UID | 1 a 255 caracteres, sem barra, contrabarra ou controle; espaço é permitido e vai percent-encoded. Percent-encode como segmento de caminho. Na criação, UID é gerado pelo servidor |
| Título | 1 a 255 caracteres, sem CR, LF ou caractere de controle, com `trim` |
| Local | Até 255 caracteres |
| Notas | Até 8.000 caracteres; multilinha permitida, mas com escape antes do `.ics` |
| Datas | ISO 8601 com deslocamento explícito ou `Z`; dia inteiro com `VALUE=DATE`; fim maior que início; duração máxima de 366 dias; ano entre 1970 e 2100 |
| Fuso | Nome IANA validado por `zoneinfo`. Padrão proposto `America/Sao_Paulo` (D1 do `01-spec`) |
| Período de consulta | Até 90 dias por chamada, conforme F2. Acima, 400 |
| Volume | Até 1.000 eventos por resposta. Acima, 422 `RESULTADO_MUITO_GRANDE` pedindo janela menor |
| Alarmes | 0 a 5, de 0 a 40.320 minutos antes |
| Convidados, organizador, anexo | Criação: 400 `VALIDACAO_FALHOU` (campo não aceito). Edição/exclusão de evento existente com `ATTENDEE`, `ORGANIZER` ou `ATTACH`: 409 `EDICAO_BLOQUEADA`. Estão fora do escopo e podem disparar e-mail ou busca externa |
| Recorrência | Leitura expande `RRULE`, `EXDATE` e exceções. Escrita na v1 aceita o subconjunto do ADR-004 (`FREQ`, `INTERVAL`, `COUNT`/`UNTIL`, `BYDAY`); `RDATE` e `RECURRENCE-ID;RANGE=THISANDFUTURE` retornam 422. v1.1 só amplia com decisão nova. |
| Idempotência | `Idempotency-Key` de 8 a 128 caracteres, guardada por 24 h. Mesma chave e mesmo corpo devolvem a mesma resposta; corpo diferente, 409 |
| SQL | Toda consulta parametrizada. Nada de interpolação de string com alias, UID, filtro ou data |
| XML da Apple | Até 5 MiB; rejeitar `DOCTYPE` e `ENTITY`; extrair só propriedades conhecidas; usar `defusedxml` se estiver disponível |

Entrada estranha: responder 400 ou 422 com código e nome do campo, sem ecoar o valor cru. Não truncar em silêncio, não "consertar" e não tentar interpretar como instrução.

### 5.2 Normalização do `.ics`

O `.ics` é gerado por um serializador central. Nada de concatenar texto do usuário direto no template.

1. **Campos fechados:** só entram título, datas, dia inteiro, local, notas e alarmes permitidos. Nome de propriedade nunca vem do cliente.
2. **Limpeza:** normalizar Unicode NFC; rejeitar NUL e os demais C0, exceto tabulação, CR e LF; quebras CR, LF, CRLF, U+2028 e U+2029 viram escape, nunca linha crua. No título, CR e LF são rejeitados; nas notas, são escapados.
3. **Escape RFC 5545 nesta ordem:** primeiro `\` vira `\\`; depois `;` vira `\;`; depois `,` vira `\,`; por fim nova linha vira `\n`. A ordem importa: escapar a barra primeiro impede que o escape de outra regra crie uma sequência ambígua.
4. **Folding:** dobrar linhas em 75 octetos, sem cortar caractere UTF-8 no meio; usar CRLF apenas na serialização.
5. **Identidade:** UID gerado no servidor; `DTSTAMP` em UTC; `SEQUENCE` incrementado em edição. Nenhum UID ou nome de propriedade controlado pelo cliente.
6. **Sem convidados:** não gerar `ATTENDEE`, `ORGANIZER` ou `ATTACH` na v1. Evento existente com essas propriedades é somente leitura para edição e exclusão.
7. **Parse-back:** antes do `PUT`, ler o `.ics` gerado com o próprio parser e conferir que há exatamente um componente, o UID confere e os campos esperados estão presentes. Se falhar, 500 e não envia.
8. **Texto estranho:** rejeitar com 422, sem truncar. Registrar só código e campo, nunca o conteúdo.

### 5.3 Atualização sem perda

| Situação | Ação |
|---|---|
| Evento com `ATTENDEE`, `ORGANIZER` ou `ATTACH` | 409 para editar ou apagar; somente leitura. Evita convite, cancelamento ou anexo inesperado |
| Propriedade desconhecida no `.ics` original | Preservar. Se o parser não conseguir preservar, 409 em vez de sobrescrever |
| Evento recorrente | Leitura expande; edição e exclusão exigem `scope` explícito, na v1.1. Sem isso, 409 |
| ETag velho | 412; reler e refazer a decisão |
| UID ou calendário diferente no corpo | 400 `VALIDACAO_FALHOU` |
| Evento maior que o limite | 413 |
| Evento não encontrado | 404 |

Editar não pode recriar o evento do zero: preservar UID, histórico, `SEQUENCE` e propriedades não editadas.

### 5.4 Saída

- **JSON apenas:** campos em allowlist, ids opacos, ETag quando aplicável. Não devolver a URL completa do CalDAV nem o shard, para não expor topologia.
- **Sem cru da Apple:** nada de XML, HTML, `.ics` bruto ou corpo de erro da Apple na resposta.
- **Sem segredo:** nenhuma resposta contém senha, token, Apple ID completo ou cabeçalho de autenticação.
- **Cabeçalhos:** `Content-Type: application/json; charset=utf-8`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'`, `X-Request-Id`. Nenhum `Access-Control-Allow-Origin`.
- **Erros:** código estável, mensagem em pt-BR e `request_id`; sem stack, sem caminho de arquivo e sem corpo de terceiro.
- **Audit F11:** devolve resumo (quando, agente, ação, alias, UID, resultado e resumo antes/depois), não as notas completas. Notas ficam no banco restrito para restauração.

## 6. Auditoria

### 6.1 O que registrar

| Evento | Campos |
|---|---|
| Escrita (criar, editar, apagar, concluir) | Data e hora em UTC, `request_id`, `token_id`, agente, ação, recurso, alias, UID, antes, depois, resultado, status da Apple, ETag, chave de idempotência e duração |
| Falha de escrita | Os mesmos campos, com código de erro. Sem segredo e sem corpo cru |
| Leitura | Data e hora, `token_id`, alias, rota, quantidade e resultado. Em log separado, 30 dias, sem conteúdo de evento |
| Falha de autenticação | Data e hora, prefixo ou `token_id` se conhecido, rota e motivo. 30 dias. Nunca o token apresentado |
| Administração (emitir, revogar, recarregar configuração) | Data e hora, usuário do sistema, ação, `token_id`, agente e escopos, resultado |
| Consulta ao audit | Quem consultou, filtros, quantidade e resultado, no log operacional, para não criar recursão |

- **Antes e depois:** guardar o snapshot completo do evento, até 64 KiB, porque o limite de entrada garante que cabe. Criar tem depois; editar tem os dois; apagar tem antes; concluir tem o status anterior e o novo.
- **Resumo na API:** a consulta F11 devolve título, horário, alias, ação e resultado, não as notas completas. Notas são dado pessoal e ficam restritas ao banco.
- **Sem segredo:** nenhum campo de audit recebe senha, token, `Authorization`, cookie ou corpo de erro da Apple.
- **Relógio:** UTC com `Z`, servidor com NTP ativo. Se o relógio estiver errado, a ordem do audit não é confiável; verificar no startup.

### 6.2 Proteção do log

- **Somente inclusão:** a API não tem rota para editar ou apagar audit. A API só faz INSERT no audit e não executa UPDATE; o DELETE fica restrito à conexão administrativa do purge, que remove apenas registros acima do prazo.
- **Acesso:** `audit:read` só para o token de operador. Consulta limita a 90 dias, 100 linhas por página e 10 consultas por minuto. Sem exportação em massa na v1.
- **Arquivo:** 600, diretório 700, dono do serviço. O mesmo vale para o backup.
- **Retenção:** 90 dias para escritas, conforme D5 do `01-spec`; 30 dias para leitura e falhas de autenticação. Purge diário; a execução do purge vai para o log operacional, não para o próprio audit.
- **Integridade:** contra o mesmo usuário ou root, o log não é à prova de adulteração. Uma cadeia de hash (`prev_hash`) é melhoria opcional da v1.1; não substitui backup e controle de acesso.

### 6.3 LGPD, no básico

| Princípio | Aplicação |
|---|---|
| Finalidade | Prestar o serviço de agenda ao usuário. Sem uso secundário, perfilização ou treino de modelo |
| Minimização | Só eventos e lembretes. Nada de e-mail, contatos, fotos ou Drive. Log operacional sem conteúdo de evento |
| Retenção | Audit de 90 dias; leitura de 30; cache em disco descartável (03 §5.2 e 05 §1), sem prazo mínimo; backup conforme decisão DS5 |
| Segurança | Token por agente, arquivo 600, loopback, audit e limites de taxa |
| Transparência e direitos | F11 mostra as escritas; o usuário pode exportar ou apagar o banco local por CLI e revogar tokens. Dados na iCloud são apagados pela Apple |
| Compartilhamento | Só com a Apple, porque é o provedor da agenda. Sem terceiros, anúncios ou analytics |
| Incidente | Revogar credenciais, avaliar risco aos titulares e decidir notificação com orientação jurídica. Não é parecer jurídico |

O usuário é o titular dos dados e decide o uso. O serviço apenas processa localmente, a pedido dele.

## 7. Rede

### 7.1 Bind, Host e navegador

- **Bind:** apenas `127.0.0.1`, porta fixa configurada, IPv4. Nunca `0.0.0.0` ou interface externa. Conferir com `ss -ltnp`.
- **Host:** exigir exatamente `127.0.0.1:<porta>`. Qualquer outro `Host` recebe 421. Isso bloqueia DNS rebinding, em que o navegador resolve um domínio do atacante para o loopback.
- **Origin:** qualquer requisição com `Origin` recebe 403. Cliente de API não manda `Origin`; navegador manda. Não existe CORS, e `OPTIONS` recebe 405.
- **Autenticação:** só `Authorization: Bearer`. Sem cookie, sem sessão, sem token em query. Isso torna CSRF por formulário inútil.
- **URI:** rejeitar URI absoluta, caminho com `..` e método não previsto. Não servir arquivos estáticos nem listagem de diretório.
- **Processo:** um processo com threads limitadas. Não usar múltiplos workers, porque limite de taxa, idempotência e audit ficam inconsistentes. SQLite com WAL e `busy_timeout`; escrita serializada.

### 7.2 Limites de taxa

Valores iniciais, ajustáveis com teste de carga, mas sem remover o limite:

| Ação | Limite por token | Burst | Resposta |
|---|---|---|---|
| Falha de autenticação | 20 por minuto no total | 5 | 429, atraso crescente |
| Leitura | 120 por minuto | 20 | 429 com `Retry-After` |
| Escrita | 30 por minuto | 5 | 429 com `Retry-After` |
| Exclusão (F6) | 10 por minuto | 2 | 429 com `Retry-After` |
| Consulta de período acima de 30 dias | 6 por minuto | 1 | 429 |
| Consulta ao audit | 10 por minuto | 2 | 429 |
| Saúde | 30 por minuto | 5 | 429 |

Além disso:

- **Concorrência com a Apple:** no máximo 2 requisições simultâneas, fila de 20. Fila cheia, 503.
- **Requisição pesada:** uma por token por vez; não deixar duas consultas de 90 dias rodarem juntas para o mesmo token.
- **Memória:** o contador é em memória e zera no reinício. É aceitável para uso local; um processo só mantém a consistência.
- **Log:** registrar `token_id` e motivo, nunca o token. Ataque de força bruta não bloqueia token válido de outro agente.

### 7.3 Timeouts, retries e circuit breaker

- **Tempos:** DNS 5 s, conexão 5 s, leitura 20 s, total 30 s por chamada à Apple; resposta ao cliente em até 35 s.
- **Retry:** no máximo 2, só em `GET` ou `REPORT`, apenas para 502, 503, 504 e timeout, com backoff e jitter. Escrita não é repetida automaticamente, para não duplicar evento. O cliente repete com a mesma `Idempotency-Key`.
- **Sem retry:** 401, 403, 404 e 412. Repetir 401 pode bloquear a conta; repetir 412 sobrescreveria dado alheio.
- **Circuito:** 5 falhas em 60 s abrem por 60 s; depois, uma tentativa de sondagem. Circuito aberto responde 503 rápido, sem martelar a Apple.
- **Apple 401:** saúde degradada, alerta e nenhuma repetição. Apple 403 ou 429: backoff.
- **Saúde:** F10 lê o último estado em cache e não chama a Apple a cada requisição. Sondagem manual no máximo uma vez por minuto.

### 7.4 Redirect do shard, SSRF e DNS rebinding

1. **Descoberta fixa:** a primeira URL é uma constante `https://caldav.icloud.com`, nunca vem do cliente nem da configuração editável.
2. **Sem credencial na descoberta:** a primeira requisição não leva `Authorization`. O Basic só é enviado depois que o host final é validado como Apple; se a descoberta exigir autenticação, validar o host de descoberta antes e nunca mandar em redirect.
3. **Allowlist:** só `https`, porta 443, host exatamente `caldav.icloud.com` ou no padrão `^p[0-9]{1,3}-caldav\.icloud\.com$`, que é o shard real (`p171-caldav.icloud.com`). Nada de `.caldav.icloud.com` genérico, IP literal, `userinfo` na URL ou outro esquema.
4. **Redirect manual:** no máximo 3 saltos, validando cada um. Não deixar a biblioteca seguir redirect sozinha, porque ela pode reenviar o `Authorization` para o destino.
5. **Cabeçalho sensível:** remover `Authorization` em todo redirect e só recriar no host Apple validado. Um redirect para outro host nunca recebe a senha de app.
6. **IP público:** resolver o host e rejeitar IP privado, loopback, link-local, multicast, reservado ou não especificado. Isso cobre DNS rebinding.
7. **Sem proxy:** ignorar `HTTP_PROXY`, `HTTPS_PROXY` e `ALL_PROXY` nas chamadas à Apple. Proxy de ambiente poderia receber o Basic. Usar um opener sem `ProxyHandler`.
8. **TLS:** contexto padrão com verificação de certificado e nome do host, TLS 1.2 ou superior. Nunca `verify=False`, CA customizada ou fallback HTTP.
9. **Cache do shard:** manter em memória; se persistir em arquivo, revalidar no startup com as mesmas regras. Nunca aceitar shard vindo de requisição.
10. **Falha fechada:** qualquer etapa inválida resulta em 503 e alerta, sem tentar outro host ou IP.

### 7.5 Endurecimento HTTP

- HTTP/1.1 com `Connection: close` por requisição, para evitar reutilização e request smuggling.
- `Content-Length` obrigatório; rejeitar `Transfer-Encoding` e a combinação com `Content-Length`.
- Limite de linha de requisição em 8 KiB, 50 cabeçalhos e 64 KiB de corpo. Cabeçalho lento estoura em 10 s.
- Sem `TRACE`, sem `OPTIONS`, sem `HEAD` e sem método fora da rota. `405` com `Allow` quando fizer sentido.
- `Server` sem versão do Python e sem detalhe de framework. `Date` é permitido.
- Buffer de resposta limitado a 1 MiB; não montar resposta gigante em memória.
- Nenhuma rota anônima. `/health` exige token válido; não existe `/debug`, `/metrics` ou `/docs`.

## 8. Checklist de aceite de segurança

Todos os testes são para executar depois, contra instância mock com credencial falsa. Nenhum toca a agenda real. Teste na conta real só com autorização escrita do usuário, em evento de teste, com remoção no mesmo dia.

| ID | Requisito | Teste que prova | Bloqueia? |
|---|---|---|---|
| S01 | Bind só no loopback | `ss -ltnp` mostra apenas `127.0.0.1:<porta>`; conexão de outro host ou interface falha | Sim |
| S02 | Segredo com permissão e falha fechada | `stat` mostra arquivo 600 e diretório 700; copiar com 644 e iniciar recusa, sem imprimir o conteúdo | Sim |
| S03 | Segredo fora do repositório e do histórico | Se houver git, `git grep` e `git log -p` com canário não encontram nada; `.gitignore` cobre `.env` e segredos | Sim |
| S04 | Segredo fora de log e resposta | Canário falso em config; forçar 400, 401, 500 e erro da Apple; `grep` em log e corpos não encontra o canário nem `Authorization` | Sim |
| S05 | Token só como hash | Inspecionar o banco: `token_hash` de 64 hex, prefixo e metadados; o token emitido não aparece em texto; busca pelo token retorna zero | Sim |
| S06 | Autenticação obrigatória | Sem token, token inválido, expirado e revogado recebem 401 com a mesma mensagem; token válido recebe 200 | Sim |
| S07 | Escopo e isolamento | Token só de leitura recebe 403 em POST, PUT e DELETE; alias fora do escopo recebe 403; F1 lista só os permitidos; `audit:read` sem escopo recebe 403 | Sim |
| S08 | Criação idempotente | Duas chamadas com a mesma `Idempotency-Key` criam um evento e devolvem a mesma resposta; corpo diferente com a mesma chave recebe 409; UID é novo; colisão recebe 412 | Sim |
| S09 | Edição sem sobrescrita | Sem `If-Match` recebe 428; ETag velho recebe 412; propriedade desconhecida é preservada; evento com `ATTENDEE` recebe 409; mudar UID ou calendário recebe 422; `SEQUENCE` sobe | Sim |
| S10 | Exclusão com atrito | Sem escopo 403; sem confirmação 400; sem `If-Match` 428; série sem `scope` 409; rota de lote 405; audit guarda o antes | Sim, antes de F6 |
| S11 | Injeção no `.ics` | Criar com notas contendo `\r\nATTENDEE:` e título com `;`, `,`, `\` e `BEGIN:VEVENT`; ler de volta: texto literal, exatamente um `VEVENT`, sem `ATTENDEE` extra; parse-back passa | Sim |
| S12 | Limites de entrada | Corpo de 1 MiB recebe 413; 1.001 eventos recebe 400 ou 422; campo extra ou duplicado recebe 422; UTF-8 inválido recebe 400; content-type errado recebe 415; cabeçalho grande recebe 431 | Sim |
| S13 | Alias e UID não escapam | Alias `../../`, `..%2f`, URL absoluta e UID com `/`, `?` ou `#` recebem 404 ou 422; nenhuma requisição sai para host externo | Sim |
| S14 | Redirect e SSRF | Mock redireciona para `http://127.0.0.1`, `https://evil.tld`, `https://caldav.icloud.com.evil.tld` e IP literal; todos bloqueiam; o shard real `p171-caldav.icloud.com` é aceito; `Authorization` não aparece no host ruim; proxy de ambiente é ignorado | Sim |
| S15 | TLS verificado | Certificado self-signed, host errado ou TLS 1.1 falha; não existe `verify=False`; só porta 443 | Sim |
| S16 | Navegador bloqueado | `Host: evil.tld` recebe 421; `Origin` recebe 403; `OPTIONS` recebe 405; resposta não tem `Access-Control-Allow-Origin` | Sim |
| S17 | Limite de taxa e concorrência | N+1 leituras recebem 429 com `Retry-After`; chamadas simultâneas à Apple nunca passam de 2; fila cheia recebe 503 | Sim |
| S18 | Timeout e circuito | Mock com atraso de 60 s responde 504 em até 35 s; 5 falhas abrem o circuito com 503 rápido; Apple 401 não é repetido; escrita não é repetida | Sim |
| S19 | Audit de escrita | Criar, editar, apagar e concluir geram linha com data, `token_id`, agente, ação, alias, UID, antes/depois, resultado; sem token ou senha; exclusão tem o antes; edição tem os dois | Sim |
| S20 | Audit consultável e imutável | Sem `audit:read` recebe 403; período acima de 90 dias recebe 400; mais de 100 linhas por página recebe 400; UPDATE e DELETE pela API falham; o purge local remove só o antigo; banco 600; F11 não devolve notas completas | Sim |
| S21 | Log operacional sem PII | Título e notas de evento canário não aparecem em log; Apple ID aparece mascarado; sem `Authorization` e sem token | Sim |
| S22 | Dependências | `python3 -m pip list` sem pacote de runtime; se houver, `pip-audit` sem alta ou crítica; Python e OpenSSL atualizados | Sim, condição se houver dependência |
| S23 | Backup protegido | Listar o backup: senha e pepper fora, ou backup cifrado; restaurar em pasta temporária e confirmar que o canário não está lá; banco restaurado com 600 | Sim |
| S24 | Rotação e revogação | Token novo funciona; antigo recebe 401 na hora; audit registra emissão e revogação; rotação da senha de app no mock deixa a saúde saudável | Sim |
| S25 | Isolamento por usuário | `ps` mostra o serviço como `appleagenda`; usuário `openbot` não lê a senha nem o banco; um agente não lê o token do outro. Se same-user, existe aceite escrito do R-01 | Decisão DS1 |
| S26 | Teste não toca a agenda real | Config de teste aponta para mock por injeção de transporte, não por variável de ambiente de produção; `grep` não acha URL real nem credencial real nos testes | Sim |

**Critério de liberação:** todos os itens "Sim" precisam passar. Falha em qualquer um bloqueia a v1 ou a função correspondente. Item "Decisão" exige aceite escrito do usuário. Nenhum teste acima pode ser executado contra a agenda real sem autorização escrita.

## 9. Riscos residuais e decisões

### 9.1 Riscos que sobram

| ID | Risco | Impacto | Mitigação | Fica com |
|---|---|---|---|---|
| R01 | Serviço e agentes no mesmo usuário Unix | Qualquer agente lê a senha, o banco e o token dos outros; o escopo vira política, não barreira | Usuário dedicado para o serviço e, se possível, separação por agente; aceite escrito se não der | Decisão DS1 |
| R02 | Senha de app é da conta inteira | CalDAV, CardDAV e IMAP; vazamento não fica restrito à agenda | Revogar rápido no Apple ID; considerar Apple ID separado; manter 2FA na conta | Decisão DS3 |
| R03 | Loopback não autentica e root lê tudo | Qualquer processo local conecta e pode fazer DoS; root ignora permissão | Token, limite de taxa e permissões; não há defesa contra root | Usuário/ambiente |
| R04 | Apple fora do nosso controle | Indisponibilidade, throttling, bloqueio de conta, retenção e mudança de endpoint | Backoff, circuito, saúde, sem retry em escrita; aceitar o risco | Apple |
| R05 | Audit pode ser adulterado pelo mesmo usuário ou root | Perda de prova e de rastro | Arquivo 600, backup, cadeia de hash opcional na v1.1; não é à prova de admin | Usuário |
| R06 | Disco ou backup sem cifra | Leitura de agenda e audit por quem tiver o arquivo | Permissão 600, backup cifrado ou exclusão da senha; decisão sobre cifrar o disco | Decisão DS5 |
| R07 | Texto de evento induz o agente | Agente segue instrução maliciosa e executa ação | API entrega como dado; consumidor não age automaticamente; escopo e audit limitam | Consumidor |
| R08 | LGPD e retenção | Exposição indevida e prazo sem base | Minimização, 90 dias, acesso restrito, exclusão local; revisão jurídica se necessário | Usuário |
| R09 | Senha de app não tem MFA próprio | Quem tem a senha entra sem segundo fator | 2FA na conta Apple, rotação, segredo isolado; app password é intencionalmente assim | Usuário/Apple |

### 9.2 Decisões propostas

| ID | Decisão | Recomendação | Se recusar |
|---|---|---|---|
| DS1 | Isolar o serviço em usuário Unix dedicado | Criar `appleagenda`; agentes continuam como `openbot` e só falam com a API | Registrar aceite do R01; o token deixa de proteger contra agente comprometido |
| DS2 | Onde os agentes guardam o token | Cofre com ACL por agente; se não houver, arquivo 600 por agente | Aceitar que, no mesmo usuário, um agente lê o token do outro |
| DS3 | Usar a conta Apple atual ou uma conta separada | Conta separada, se der para compartilhar os calendários; reduz o raio de dano | Aceitar R02 e revogar rápido em incidente |
| DS4 | Habilitar F6, exclusão | Só na v1.1, com token de exclusão dedicado a um agente confiável; padrão desligado (`AGENDA_ALLOW_DELETE=false`) | Manter exclusão desligada; criar e editar continuam |
| DS5 | Retenção e backup | Audit de 90 dias; backup cifrado ou sem a senha; testar restauração | Definir outro prazo e assumir o risco de retenção |
| DS6 | Quem lê o audit | Só o token de operador, guardado pelo usuário ou pelo Líder | Se um agente comum tiver `audit:read`, ele vê dados de todos |

### 9.3 Resposta a incidente

1. **Token exposto:** revogar o token, emitir outro, revisar o audit do período e avisar o usuário. Se o token era de operador, revisar também as consultas ao audit.
2. **Senha de app exposta:** revogar a senha específica no Apple ID, criar outra, atualizar o arquivo, reiniciar e verificar a saúde. Se houver suspeita de comprometimento da conta, trocar a senha da conta e revisar dispositivos e sessões.
3. **Host comprometido:** parar o serviço, preservar o audit e os logs, revogar todos os tokens e a senha de app, reconstruir o ambiente e só então religar. Não apagar evidência antes da análise.
4. **Exclusão acidental:** usar o snapshot do audit para recriar o evento, conferir com o usuário e registrar a recuperação. CalDAV não tem lixeira; o snapshot é a única rede de proteção.
