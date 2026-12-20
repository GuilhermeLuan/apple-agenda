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

**v1.0.0** implementada no código: F1–F4 e F7–F12 (leitura de calendários,
eventos e lembretes; criação de evento e lembrete; conclusão idempotente de
lembrete; saúde; auditoria; token por agente com escopo), com validação
estrita, idempotência, redaction de segredo e limites HTTP. F5/F6 (edição e
exclusão de eventos) ficam para a v1.1. DS1 (usuário dedicado `agenda`) e DS5 (backup cifrado)
foram decididas; deploy no servidor e rodada contra a agenda real dependem de
acesso/credenciais do operador.
