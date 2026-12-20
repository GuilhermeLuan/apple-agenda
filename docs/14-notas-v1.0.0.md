# Notas de versão — v1.0.0

Data: 2026-12-19.

Esta é a primeira versão da API local de agenda e lembretes da Apple. Ela roda
em `127.0.0.1:8787` e concentra a senha de app no servidor, com um token por
agente, escopo por calendário e auditoria de escritas.

## O que entrou

| ID | Funcionalidade | Estado |
|---|---|---|
| F1 | Listar calendários permitidos pelo token | Aceito |
| F2 | Listar agenda por período com recorrência, EXDATE, cancelamento e fuso | Aceito |
| F3 | Ler um evento por id (evento, mestre ou ocorrência) | Aceito |
| F4 | Criar evento com validação, idempotência, parse-back e leitura de volta | Aceito |
| F7 | Criar lembrete com serialização segura | Aceito |
| F8 | Listar lembretes pendentes, ordenados por vencimento | Aceito |
| F9 | Concluir lembrete de forma idempotente | Aceito |
| F10 | Saúde do serviço com último estado em cache e verificação ativa | Aceito |
| F11 | Auditoria consultável de escritas, sem notas na resposta | Aceito |
| F12 | Token por agente com escopo central em todas as rotas | Aceito |

Também entraram: validação estrita de JSON/limites, `Host`/`Origin`/métodos,
limite de taxa, `Idempotency-Key` por rota/token, migração 002, healthcheck
por CLI, contador de erros em memória, CLI de status e redaction de segredo em
log.

## O que ficou de fora

- **F5 (editar/mover evento)** e **F6 (apagar evento)** são v1.1 (`INI-40`,
  `INI-39`) e continuam desligados por decisão de segurança (B8).
- Paginação/filtros extras do audit, múltiplas contas Apple, Google, anexos,
  convidados e webhooks estão fora da v1.
- Deploy no servidor, instalação de Docker e publicação da imagem `v1.0.0`
  dependem de autorização e execução do operador (`INI-4`, `INI-34`).

## Limitações conhecidas

- A rodada real curta de 2026-12-20 cobriu saúde, leitura de calendários,
  eventos e leitura de lembretes, criação/replay/leitura e remoção de um evento
  de teste e auditoria (ver `docs/12-regressao-v1.md`). Ela revelou que o
  `.well-known/caldav` da Apple responde 400 e que o `PROPFIND` traz a coleção
  do calendário; ambos foram corrigidos no cliente CalDAV. A lista real
  a lista observada então como `Lembretes ⚠️` não casava com o alias fixo
  `lembretes`; o mapeamento configurável de aliases entrou na v1.1. Na
  reverificação real de 2026-12-20 o CalDAV ainda retornava `Lembretes ⚠️`
  (embora a interface mostre "Lembretes"), e o alias configurado passa a
  enxergá-la.
- **DS1** (usuário dedicado `agenda`) e **DS5** (backup cifrado) foram
  decididas pelo usuário em 2026-12-19; a aplicação no servidor entra no
  deploy.
- O circuit breaker e a fila de duas requisições simultâneas à Apple estão
  implementados, mas sem teste de carga dedicado.
- `pip-audit` depende do CI; não foi executado neste ambiente.

## Upgrade/deploy

1. DS1/DS5 estão decididas (usuário dedicado `agenda`; backup cifrado).
2. Prepare `/etc/apple-agenda/apple-agenda.env` (600), a chave
   `/etc/apple-agenda/backup.key` (600), `data/` e `logs/` com dono 10001, e
   rode `docker compose up -d` com a tag `1.0.0` (quando a imagem for
   publicada pelo workflow).
3. Emita o token de operador e guarde em arquivo 600.
4. Confira `GET /v1/health` e faça o backup inicial conforme `docs/09-operacao.md`.

A aprovação final do usuário (`INI-41`) deve ser registrada antes de declarar
a versão em produção.

> **Atualização (2026-12-20):** a v1.0.0 foi publicada no GHCR e está rodando
> no `init01` via Komodo, com OpenBot já acessando a API. A evolução para v1.1
> (F5/F6, aliases configuráveis e presets no CLI) está em
> [docs/15-notas-v1.1.md](15-notas-v1.1.md) e a operação atual em
> [docs/09-operacao.md](09-operacao.md).
