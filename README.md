# Apple Agenda API

API HTTP local que dá aos agentes do OpenBot acesso controlado ao calendário e
aos lembretes da Apple, com token por agente, escopo por calendário e auditoria
de toda escrita.

Roda em `127.0.0.1:8787`, fala CalDAV com o iCloud usando uma senha de app
guardada só no servidor, e não abre porta para a rede.

## Documentos

| Documento | Assunto |
|---|---|
| [docs/00-contexto.md](docs/00-contexto.md) | Problema, usuário e limites |
| [docs/01-spec.md](docs/01-spec.md) | Funcionalidades F1–F12 e critérios de aceite |
| [docs/02-seguranca.md](docs/02-seguranca.md) | Modelo de ameaça, tokens, bloqueadores B1–B8 |
| [docs/03-arquitetura.md](docs/03-arquitetura.md) | Stack, ADRs, pastas |
| [docs/04-contrato-api.md](docs/04-contrato-api.md) | Rotas, envelope e catálogo de erros |
| [docs/05-dados.md](docs/05-dados.md) | Esquema SQLite, índices, retenção |
| [docs/06-interfaces.md](docs/06-interfaces.md) | Contrato interno entre módulos |
| [docs/07-definicao-de-pronto.md](docs/07-definicao-de-pronto.md) | O que precisa para entrar na `main` |
| [docs/09-operacao.md](docs/09-operacao.md) | Operação, Komodo, tokens, aliases, backup e volta atrás |
| [docs/15-notas-v1.1.md](docs/15-notas-v1.1.md) | Notas da v1.1: F5/F6, aliases configuráveis e presets |

O padrão de revisão de código está no `07`; mudança de rota, campo ou código de
erro exige issue e aviso ao Arquiteto antes do merge.

## Rodar localmente

```bash
python3 -m pytest -q          # suíte de testes, sem rede e sem Apple
```

Subir o serviço fora do container, com a senha de app em arquivo `600` (nunca
no comando, para não ficar no histórico do shell):

```bash
cp .env.example /etc/apple-agenda/apple-agenda.env
chmod 600 /etc/apple-agenda/apple-agenda.env
$EDITOR /etc/apple-agenda/apple-agenda.env   # preencha APPLE_ID e APPLE_APP_PASSWORD

AGENDA_ENV_FILE=/etc/apple-agenda/apple-agenda.env python3 -m agenda
curl -s http://127.0.0.1:8787/v1/health
```

O serviço recusa subir se o arquivo tiver permissão mais larga que `600`.

A senha nunca vai para log, resposta, `argv` do processo nem repositório. Em
produção ela fica em `/etc/apple-agenda/apple-agenda.env`, com permissão `600`,
fora do projeto.

## Container

`Dockerfile` e `docker-compose.yml` estão na raiz, com a imagem publicada no
GHCR pelo workflow `.github/workflows/publish.yml`: push na `main` publica
`latest` e `sha-<commit>`, enquanto tags `vX.Y.Z` publicam a versão (`1.0.0`,
`1.0`); PR para `main` roda testes e valida o build sem publicar. O
`docker-compose.yml` usa `ghcr.io/SEU_USUARIO/apple-agenda`: troque pelo dono
do repositório ou defina `AGENDA_IMAGE`.

```bash
docker compose up -d
docker compose logs -f
```

## Estado

**v1.1 em código** (sobre a v1.0.0 em produção): F1–F12 completas, incluindo
**F5** (`PATCH /v1/events/{id}`, edição/movimentação com `If-Match` e escopo de
série/ocorrência) e **F6** (`DELETE /v1/events/{id}`, exclusão com dupla
confirmação e **desligada por padrão** via `AGENDA_ALLOW_DELETE=false`), além de
aliases de calendário/lista configuráveis (`AGENDA_ALIAS_<ALIAS>`, ex.:
`AGENDA_ALIAS_LEMBRETES="Lista de Casa"`) e presets no CLI de tokens
(`--preset leitura|escrita|exclusao --alias ...` ou `--todos`).

A **v1.0.0** está publicada no GHCR e rodando no `init01` via Komodo desde
2026-12-20, com OpenBot acessando a API em `http://127.0.0.1:8787`; detalhes
operacionais em [docs/09-operacao.md](docs/09-operacao.md) e as novidades da
v1.1 em [docs/15-notas-v1.1.md](docs/15-notas-v1.1.md). DS1 (usuário dedicado
`agenda`) e DS5 (backup cifrado) foram decididas e aplicadas no deploy.

## Blocking Go Live

Checklist do que falta fazer no Komodo para a v1.1 ir ao ar:

- [ ] Após o merge do PR, publicar a imagem da v1.1 (tag `v1.1.0` ou usar `latest`/`sha-<commit>` gerado pelo push na `main`) e apontar a stack `apple-agenda` no Komodo para essa imagem com redeploy
- [ ] Conferir o nome exibido da lista no CalDAV/iCloud e definir `AGENDA_ALIAS_LEMBRETES` no Environment do Komodo com o nome exato retornado pelo servidor (na verificação real de 2026-12-20 o CalDAV ainda retornou `Lembretes ⚠️`, embora a interface mostre `Lembretes`; com o padrão `Lembretes` o alias já casa); após o redeploy, chamar `GET /v1/calendars` uma vez para atualizar o cache de nomes
- [ ] Confirmar que `AGENDA_ALLOW_DELETE` está ausente ou `false` no Environment do Komodo; só mudar para `true` com token de exclusão dedicado e decisão DS4 registrada
- [ ] Conferir que `AGENDA_ENV_FILE=""` e que `APPLE_ID`, `APPLE_APP_PASSWORD` e as variáveis `AGENDA_*` continuam no Environment do Komodo (não no repositório), e que `data/` e `logs/` do host em `/home/guilherme/komodo/root/stacks/apple-agenda` seguem com dono `10001:10001`
- [ ] Depois do redeploy, validar `GET /v1/health`, `GET /v1/calendars`, `GET /v1/reminders` e o acesso do OpenBot; executar a rodada real autorizada de F5/F6 (INI-48)
- [ ] Criar o primeiro backup cifrado e registrar a política de rotação/validade do token do OpenBot (INI-47)
