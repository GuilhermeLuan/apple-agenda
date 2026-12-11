# 00 - Contexto e fatos verificados

Documento base do projeto. Todo agente parte daqui. Fatos abaixo foram testados de verdade contra a conta iCloud do usuário em 10/12/2026; não são suposição.

## 1. O que já funciona hoje

Existe uma ponte CalDAV operando a partir deste servidor:

- Descoberta: `https://caldav.icloud.com` responde e redireciona para o shard da conta (neste caso `p171-caldav.icloud.com`). O shard precisa ser descoberto, não fixado em código.
- Autenticação: HTTP Basic com Apple ID + senha específica de app (Apple ID em `appleid.apple.com` > Sign-In and Security > App-Specific Passwords).
- Leitura: `PROPFIND` lista calendários e listas de tarefas; `REPORT` com `calendar-multiget`/`calendar-query` sem filtro de data retorna os eventos.
- Escrita: criação de evento (`PUT` de `.ics`) testada e conferida por leitura de volta. Criação, leitura e exclusão de lembrete (VTODO) testadas.
- Volume real: 4 calendários (Pessoal 20, Trabalho 26, Faculdade 9, Estudos 45 eventos) e 1 lista de lembretes ("Lembretes"). Total de 100 eventos, ordem de grandeza pequena.

## 2. Limitações do endpoint da Apple (medidas, não supostas)

1. `calendar-query` com `time-range` devolve HTTP 400 nesse endpoint. Estratégia que funciona: baixar os eventos e filtrar por data no nosso lado.
2. Evento recorrente é um único recurso com `RRULE`. Para "próximos 7 dias" é preciso expandir a regra no cliente. Ainda não implementado.
3. Não há API REST oficial de calendário da Apple; CalDAV é o caminho. E-mail iCloud, contatos (CardDAV), Fotos, Drive, Notas e iCloud não são cobertos por este projeto.

## 3. Por que uma API no meio

Hoje a senha de app fica exposta a cada agente que precise de agenda. A senha de app autentica como a conta Apple em qualquer serviço que aceite esse tipo de senha (CalDAV, CardDAV, IMAP), ou seja, é mais larga que o uso pretendido. Com um serviço local:

- A credencial fica só no serviço, lida de arquivo restrito ou variável de ambiente.
- Cada agente recebe um token com escopo (ler, criar, apagar).
- Toda escrita vai para log auditável.
- Trocar Apple por Google no futuro afeta só o serviço.

## 4. Ambiente do servidor (verificado)

| Item | Estado |
|---|---|
| Python | 3.12.3 (`/usr/bin/python3`) |
| SQLite | biblioteca `sqlite3` 3.45.1 disponível; CLI `sqlite3` não instalada |
| curl | disponível |
| Node, Docker, sqlite3 CLI | não instalados |
| Rede | serviço deve escutar em `127.0.0.1`, sem porta exposta para fora |
| Custo | nada pago: sem serviço externo, sem banco gerenciado, sem fila |

## 5. Consumidores previstos

- Agentes OpenBot (ex.: resumo diário das 7h30, consulta de agenda por pedido no chat).
- Futuro: automações que criam lembrete a partir de e-mail ou de edital.
- Nesta fase não há interface gráfica. O "usuário" da API é um agente ou o terminal.

## 6. Regras desta fase

- Fase 1 é **somente planejamento e documentação**. Nenhum código de produção, nenhum deploy, nenhum teste que escreva ou apague dado real na agenda do usuário.
- Tudo em português do Brasil.
- Cada agente escreve apenas o seu arquivo em `docs/`, sem editar o dos outros.
- Sem serviço pago. Sem dependência que não esteja no servidor.
- Decisão que dependa do usuário deve ser marcada como "decisão proposta" e levada ao Líder.
