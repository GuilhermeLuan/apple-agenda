# 09. Operação

Manual curto de quem fica com o serviço no dia a dia: subir, derrubar,
reiniciar, rotacionar segredo, emitir token, voltar versão, fazer backup e
resolver os erros que já apareceram.

Vale para a instalação em Docker Compose na raiz do projeto, decidida em
`docs/03-arquitetura.md` §6, e para o deploy em produção no `init01` via
Komodo. A porta é só `127.0.0.1:8787`, nada de fora da máquina alcança a API.

## Deploy atual no init01 (Komodo)

O deploy da v1.0.0 foi feito pelo Komodo, não por `docker compose` manual na
raiz do repositório. O que já está valendo:

- stack `apple-agenda` no `init01`, imagem `ghcr.io/guilhermeluan/apple-agenda:1.0.0`,
  com `network_mode: host` e o processo ouvindo em `127.0.0.1:8787`;
- banco e logs no host em `/home/guilherme/komodo/root/stacks/apple-agenda`
  (`data/` e `logs/`), com dono `10001:10001`;
- segredos (`APPLE_ID`, `APPLE_APP_PASSWORD`) e variáveis `AGENDA_*` no
  **Environment** do Komodo, não no repositório; o compose define
  `AGENDA_ENV_FILE=""` para o app não tentar abrir o caminho do host dentro do
  container;
- OpenBot já alcançou a API em `http://127.0.0.1:8787` com token guardado no
  cofre dele.

No Komodo, mudanças de ambiente (inclusive `AGENDA_ALIAS_*` e
`AGENDA_ALLOW_DELETE`) são feitas no Environment da stack e aplicadas com
redeploy/recreate do serviço. Os comandos de `docker compose` abaixo continuam
válidos para instalação manual e servem de referência para o que a stack faz.

## Antes de começar

**Decisão DS1 registrada (2026-12-19):** o serviço roda com usuário dedicado
`agenda`, sem shell. No container esse usuário é o uid/gid `10001`; no host,
os diretórios de dados/log são do `10001` e o serviço nunca roda como
`openbot`. Em instalação sem Docker, crie o usuário de sistema `agenda`
(`useradd --system --no-create-home --shell /usr/sbin/nologin agenda`) e rode
o processo como ele.

Nada aqui pede Docker instalado, mas os comandos abaixo pressupõem um host com
Docker e o plugin `docker compose`. O que precisa existir:

```bash
sudo mkdir -p /etc/apple-agenda && sudo chown root:root /etc/apple-agenda
sudo chmod 700 /etc/apple-agenda
sudo install -m 600 /dev/null /etc/apple-agenda/apple-agenda.env
sudo $EDITOR /etc/apple-agenda/apple-agenda.env   # APPLE_ID e APPLE_APP_PASSWORD
# chave de backup cifrado (DS5), 600, fora do backup
sudo sh -c 'openssl rand -out /etc/apple-agenda/backup.key 32 && chmod 600 /etc/apple-agenda/backup.key'
mkdir -p data logs && sudo chown -R 10001:10001 data logs
```

`data/` e `logs/` ficam ao lado do `docker-compose.yml` e pertencem ao uid 10001,
o mesmo do processo dentro do container. Sem isso, o container sobe sem
conseguir gravar banco e log.

## Rede e variáveis do compose

O container usa `network_mode: host`: o processo escuta em `127.0.0.1:8787`
dentro do próprio espaço de rede, e publicar porta por bridge não o alcançaria
(o Docker encaminha para o IP do container, onde ele não escuta). Com rede do
host, a API fica exatamente no loopback da máquina, como o `02` §7.1 exige, e
não existe `ports:` a conferir.

Variáveis conferidas contra o `agenda/config.py`: `AGENDA_HOST`, `AGENDA_PORT`,
`AGENDA_DB_PATH`, `AGENDA_LOGS_DIR`, `AGENDA_TZ_PADRAO`,
`AGENDA_JANELA_MAX_DIAS`, `AGENDA_ALLOW_DELETE`, `AGENDA_LOG_LEVEL`,
`APPLE_ID`, `APPLE_APP_PASSWORD` e os opcionais `AGENDA_ALIAS_PESSOAL`,
`AGENDA_ALIAS_TRABALHO`, `AGENDA_ALIAS_FACULDADE`, `AGENDA_ALIAS_ESTUDOS`,
`AGENDA_ALIAS_LEMBRETES`. Não use `AGENDA_DB` nem `AGENDA_LOG_DIR`, que era o
nome antigo no compose e fazia o serviço tentar gravar em `/app`, que é somente
leitura.

### Aliases de calendário/lista

Os escopos dos tokens usam os nomes canônicos `pessoal`, `trabalho`,
`faculdade`, `estudos` e `lembretes`. O nome exibido no iCloud é só o alvo do
alias e pode ser trocado no Environment do Komodo, em
`AGENDA_ALIAS_<ALIAS>` (comparação sem diferenciar acento, caixa ou espaços):

```text
# exemplo: só defina se o nome exibido no iCloud for diferente do padrão
AGENDA_ALIAS_LEMBRETES=Lista de Casa
AGENDA_ALIAS_PESSOAL=Pessoal
AGENDA_ALIAS_TRABALHO=Trabalho
AGENDA_ALIAS_FACULDADE=Faculdade
AGENDA_ALIAS_ESTUDOS=Estudos
```

Assim uma lista chamada, por exemplo, `Lista de Casa` funciona com o escopo
`reminders:lembretes:*` sem renomear a lista no iCloud; com o nome padrão
`Lembretes` não é necessário definir nada. Use sempre o nome exibido que o
CalDAV retorna: na reverificação de 2026-12-20 a lista aparecia como
`Lembretes ⚠️` no servidor, embora a interface mostrasse "Lembretes". Depois de trocar o mapeamento,
reinicie a stack e chame `GET /v1/calendars` uma vez com um token que tenha
leitura para atualizar o cache de nomes; se o valor estiver vazio, duplicado ou
apontar dois aliases para o mesmo calendário, o boot falha fechado com
`configuração inválida`.

Confira depois de subir:

```bash
docker compose config | grep -E "AGENDA_DB_PATH|AGENDA_LOGS_DIR"
```

Enquanto isso, os comandos de token nesta página levam `--db` explícito, para
não dependerem da variável errada; o caminho passado é o que o serviço estiver
usando de fato.

## 1. Subir e derrubar

```bash
docker compose pull          # baixa a imagem fixada em AGENDA_IMAGE
docker compose up -d         # sobe em segundo plano
docker compose logs -f api   # acompanha o log (o mesmo que vai para logs/app.log)
```

Conferir saúde:

```bash
docker compose ps            # STATUS deve ficar "healthy"
curl -s http://127.0.0.1:8787/v1/health
```

O healthcheck do compose abre um socket TCP na porta 8787 a cada 30s, com
`start_period` de 10s e 3 tentativas, então leva perto de 1 minuto para o
`ps` sair de `starting` para `healthy`. O `/v1/health` exige token válido,
confere o banco de verdade e responde com o último resultado em cache; a
verificação ativa da credencial/CalDAV roda a cada 5 min em thread própria
(ou manualmente por `python -m agenda.cli.healthcheck`). Antes da primeira
verificação, credencial e CalDAV aparecem como `unknown`.

Operações do dia a dia:

```bash
docker compose restart api   # reinício do processo, volumes intactos
docker compose stop api      # para sem remover o container
docker compose down          # remove o container; ./data e ./logs ficam no host
```

`down` sem `-v` não apaga dado: os volumes são pastas do host. Nunca use
`down -v` aqui, e nunca apague `data/` para "resolver" erro de banco.

## 2. Reinício do host

`restart: unless-stopped` traz o container de volta sozinho quando a máquina
reinicia, desde que ninguém tenha rodado `docker compose stop` ou `down` antes.

Depois do reinício, conferir nesta ordem:

```bash
docker compose ps
curl -s http://127.0.0.1:8787/v1/health
tail -n 50 logs/app.log
```

O banco em `./data` sobrevive, a migração já aplicada não roda de novo e a
auditoria continua lá. Se o container ficou `exited (2)`, o motivo está no log
(`banco recusado no boot` ou `configuração inválida`), ver seção 7.

## 3. Rotação da senha de app da Apple

Quando a senha de app vazar, expirar ou for revogada:

1. Gerar uma senha de app nova em `appleid.apple.com`, no formato
   `xxxx-xxxx-xxxx-xxxx`.
2. Editar o arquivo com modo 600, sem passar a senha por `argv` nem por
   variável de shell:

   ```bash
   sudo chmod 600 /etc/apple-agenda/apple-agenda.env
   sudo $EDITOR /etc/apple-agenda/apple-agenda.env   # troque APPLE_APP_PASSWORD
   sudo stat -c '%a %U:%G' /etc/apple-agenda/apple-agenda.env   # esperado: 600 root:root
   ```

3. Recriar o container para ler o env_file de novo:

   ```bash
   docker compose up -d --force-recreate
   ```

4. Conferir:

   ```bash
   docker compose ps
   curl -s http://127.0.0.1:8787/v1/health
   docker compose logs --since 5m api | grep -i "CREDENCIAL_APPLE_INVALIDA"
   ```

   O `/v1/health` não chama a Apple na hora; ele mostra o último resultado da
   verificação ativa (5 min) ou do CLI `python -m agenda.cli.healthcheck`. A
   prova imediata é uma leitura (`GET /v1/calendars`) com token válido: se
   passar, a credencial nova vale.

5. Revogar a senha antiga em `appleid.apple.com`.

Se esquecer a revogação, a senha antiga continua válida e quem tiver acesso a
ela mantém acesso ao calendário, aos contatos e ao e-mail da conta Apple. A
rotação só termina com a revogação feita.

## 4. Emissão e revogação de token

Um token por agente, com escopo por calendário. O valor em claro aparece uma
única vez; o banco guarda só o hash.

Emitir com preset (recomendado):

```bash
# leitura/escrita (sem delete) em um alias
docker compose exec api python -m agenda.cli.tokens emitir \
  --db /var/lib/apple-agenda/agenda.db \
  --agente front --preset escrita --alias pessoal

# preset aplicado a todos os aliases canônicos
docker compose exec api python -m agenda.cli.tokens emitir \
  --db /var/lib/apple-agenda/agenda.db \
  --agente resumo-diario --preset leitura --todos

# um agente confiável com todas as ações em todos os aliases:
# escrita (read+create+update) + exclusão (delete+read) para --todos
docker compose exec api python -m agenda.cli.tokens emitir \
  --db /var/lib/apple-agenda/agenda.db \
  --agente openbot --preset escrita --todos --preset exclusao --todos
```

Também é possível continuar usando `--escopo` granular:

```bash
docker compose exec api python -m agenda.cli.tokens emitir \
  --db /var/lib/apple-agenda/agenda.db \
  --agente front \
  --escopo events:pessoal:read \
  --escopo events:pessoal:create
```

As ações aceitas são `read`, `create`, `update` e `delete`, e o alias do
calendário tem que ser um dos canônicos (`pessoal`, `trabalho`, `faculdade`,
`estudos`, `lembretes`). Presets são `leitura` (`read`), `escrita`
(`read+create+update`, sem delete) e `exclusao` (`delete+read`, porque apagar
exige ETag). `--alias` pode ser repetido; `--todos` expande o preset para todos
os aliases. O token guarda escopos concretos, nunca `*`. Para incluir
`audit:read` de operador, use `--escopo audit:read --operador`.

O F6 (exclusão) continua **desligado por padrão**: mesmo com token de
exclusão, a rota responde 403 enquanto `AGENDA_ALLOW_DELETE` não for `true` no
Environment. Só habilite com token dedicado e decisão DS4 registrada.

Guardar o valor na hora, em arquivo 600 do agente (ou no cofre dele), e nunca
em chat, issue, URL ou histórico de shell. Sem cofre, o combinado é arquivo
600 por agente, com o risco A14 aceito (DS2).

Listar e revogar:

```bash
docker compose exec api python -m agenda.cli.tokens listar \
  --db /var/lib/apple-agenda/agenda.db

docker compose exec api python -m agenda.cli.tokens revogar \
  --db /var/lib/apple-agenda/agenda.db \
  --token-id <uuid>
```

A revogação vale na hora: a requisição seguinte daquele token recebe
`401 TOKEN_INVALIDO`. Revogar não apaga o histórico de auditoria do agente.

## 5. Volta atrás de versão

A imagem é fixada por tag. Para voltar, aponte para a tag anterior e recrie:

```bash
AGENDA_IMAGE=ghcr.io/guilhermeluan/apple-agenda:<versao-anterior> \
  docker compose up -d --force-recreate
```

Tempo esperado: o pull da imagem mais 10 a 40 segundos até o healthcheck
marcar `healthy` (start_period 10s, intervalo 30s). Com a imagem já em cache,
fica perto de 1 minuto no total.

Conferir:

```bash
docker compose ps
curl -s http://127.0.0.1:8787/v1/health
docker compose logs --since 5m api
```

Atenção ao banco: voltar o código não desfaz migração. Se a versão anterior
conhece um esquema mais antigo que o arquivo em disco, o boot falha de
propósito (`SchemaMaisNovoError`, exit 2) em vez de rebaixar dado em produção.
Nesse caso a saída é restaurar o backup feito antes da atualização, seção 6.

Para voltar à versão fixa do compose, rode `docker compose up -d --force-recreate`
sem a variável. No Komodo, aponte a imagem da stack para a tag anterior no
Environment/painel e faça redeploy; confira o `/v1/health` e os logs do mesmo
jeito.

## 6. Banco e backup (DS5: cifrado)

**Decisão DS5 registrada (2026-12-19):** o backup é **cifrado** com chave
guardada fora do backup, em `/etc/apple-agenda/backup.key` modo `600`. Nunca
copie a chave junto do arquivo `.enc` nem a coloque em mídia/nuvem sem cifra.

O banco é um SQLite só, em `./data/agenda.db` no host
(`/var/lib/apple-agenda/agenda.db` no container). Ao lado ficam `agenda.db-wal`
e `agenda.db-shm`, porque o modo é WAL. Ele guarda tokens (hash), idempotência
e a auditoria de escritas.

Por que não copiar com `cp`: com WAL, parte das transações está no arquivo
`-wal`, então `cp agenda.db` pode sair sem os últimos commits ou com estado
inconsistente. O caminho certo é o CLI abaixo, que usa `Connection.backup()`,
confere `PRAGMA quick_check` e cifra com `openssl enc` (AES-256-CBC + PBKDF2).
O arquivo decifrado temporário é removido ao final.

Backup com o serviço parado:

```bash
docker compose stop api
docker compose run --rm api python -m agenda.cli.backup criar \
  --db /var/lib/apple-agenda/agenda.db \
  --destino /var/lib/apple-agenda/backup-2026-12-19.db.enc \
  --chave /etc/apple-agenda/backup.key
docker compose start api
```

Restaurar (o destino não pode existir; guarde o banco quebrado antes):

```bash
docker compose stop api
mv data/agenda.db data/agenda.db.quebrado
rm -f data/agenda.db-wal data/agenda.db-shm
docker compose run --rm api python -m agenda.cli.backup restaurar \
  --origem /var/lib/apple-agenda/backup-2026-12-19.db.enc \
  --destino /var/lib/apple-agenda/agenda.db \
  --chave /etc/apple-agenda/backup.key
docker compose start api
curl -s http://127.0.0.1:8787/v1/health
```

`criar`/`restaurar` recusam sobrescrever destino existente e recusam chave com
permissão mais larga que `600`. A restauração foi testada em 2026-12-19 por
`tests/test_backup_crypto.py` (quick_check, dados e modo 600; arquivo cifrado
sem cabeçalho SQLite nem dado pessoal em claro).

## 7. Quando algo dá errado

Sintoma, causa provável e o que fazer. Antes de tudo, `docker compose logs --since 10m api`
e `docker compose ps`.

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| Container `exited (2)` com `banco recusado no boot` | SQLite corrompido, disco cheio, migração falhou ou banco de versão mais nova que o código | Ver o log completo. Disco: liberar espaço. Banco novo demais: voltar o código, não o banco. Corrompido: restaurar backup da seção 6, sem apagar `data/` |
| Container `exited (2)` com `configuração inválida` | `APPLE_ID` ou `APPLE_APP_PASSWORD` vazio no env_file | Editar o arquivo 600 e `docker compose up -d --force-recreate` |
| Container não sobe e o log cita `/app/data` ou `/app/logs` somente leitura | Alguém voltou `AGENDA_DB`/`AGENDA_LOG_DIR` no compose | Usar `AGENDA_DB_PATH`/`AGENDA_LOGS_DIR` e recriar o container |
| `503 CREDENCIAL_APPLE_INVALIDA` | Senha de app errada, revogada ou expirada | Rotação da seção 3: gerar nova, trocar no arquivo 600, recriar, revogar a antiga |
| `503 APPLE_INDISPONIVEL` | Timeout, erro 5xx da Apple ou rede de saída bloqueada | Nada foi alterado. Repetir depois; se persistir, testar a saída de rede do host e o status do iCloud |
| `503 BANCO_INDISPONIVEL` no `/v1/health` | Arquivo do banco ausente, vazio ou esquema não migrado | Conferir o volume `./data`, dono 10001 e o log de boot; migração roda sozinha no start |
| `exited (1)` com `não foi possível abrir o socket` ou `address already in use` | Outra coisa ocupando a 8787 | `ss -ltnp \| grep 8787`, parar o outro processo ou serviço, subir de novo |
| Arquivo de ambiente com permissão errada (`644` ou dono errado) | Cópia sem `chmod`, edição como outro usuário | `chmod 600` e dono `root:root`. A versão atual não recusa o boot por permissão, então esse check é manual: `stat -c '%a %U:%G' /etc/apple-agenda/apple-agenda.env` tem que dar `600 root:root` |
| `401 TOKEN_INVALIDO` em agente que funcionava | Token revogado, expirado ou banco restaurado de antes da emissão | `listar` na seção 4, conferir `revogado_em` e `expira_em`, emitir um novo se preciso |
| Calendário/lista não aparece em `/v1/calendars` ou lembretes vêm `count=0` | Nome exibido no iCloud diferente do alvo do alias (ex.: `Lista de Casa` vs `Lembretes`) | Conferir `AGENDA_ALIAS_<ALIAS>` no Environment, reiniciar e chamar `GET /v1/calendars`; nomes duplicados/vazios falham no boot |
| `DELETE /v1/events/{id}` responde 403 mesmo com token de exclusão | `AGENDA_ALLOW_DELETE` está `false` (padrão) | Decidir DS4 e ligar `AGENDA_ALLOW_DELETE=true` no Environment com token dedicado; sem isso F6 fica desligada |
| `PATCH`/`DELETE` retorna 428 ou 412 | Falta `If-Match` ou a revision lida está vencida | Ler o evento de novo e enviar a `revision` atual em `If-Match`; o servidor não sobrescreve dado alheio |
| `down` e o container não volta no boot do host | Alguém rodou `stop`/`down`, ou a política `restart` foi alterada | `docker compose up -d`, depois conferir `restart: unless-stopped` no compose |

## Decisões de operação

- **DS1, usuário Unix:** decidido em 2026-12-19 — usuário dedicado `agenda`
  (uid/gid `10001` no container), nunca `openbot`. Aplicado no deploy em
  Komodo: `data/` e `logs/` do host são do `10001:10001`.
- **DS5, backup:** decidido em 2026-12-19 — backup cifrado com chave 600 fora
  do arquivo de backup; restauração automatizada coberta por teste.
- **Deploy:** v1.0.0 rodando no `init01` via Komodo desde 2026-12-20, com
  OpenBot validado. A v1.1 (F5/F6, aliases configuráveis e presets no CLI)
  está no código; para produção, publique/tague a imagem e faça redeploy da
  stack com a tag fixada.
