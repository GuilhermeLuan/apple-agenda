# 01 - Especificação de Produto (Fase 1)

Base: `00-contexto.md`. Fatos ali são premissa; nada aqui os contradiz.

## 1. Problema e por que agora

Hoje cada agente que precisa de agenda carrega a senha de app da Apple, que autentica a conta em vários serviços e não tem escopo. Não existe registro de quem criou, alterou ou apagou um compromisso, então um erro de escrita some sem rastro. Também não há como limitar o dano de um agente: quem lê pode apagar. Centralizar em um serviço local com token por agente e log de escrita resolve isso. **Por que agora:** o resumo diário das 7h30 e o uso no chat já dependem de agenda confiável, e manter a senha exposta é um risco aceito só temporariamente.

## 2. Usuários e casos de uso

| Consumidor | Para quê | Frequência |
|---|---|---|
| Agente de resumo diário (7h30) | Listar os próximos 7 dias com recorrência resolvida, ler os eventos do dia e criar lembretes | Diária |
| Agente de chat | Consultar período, ler, criar, editar evento ou lembrete a pedido do usuário | Sob demanda |
| Automação futura (edital, e-mail) | Criar lembrete ou evento a partir de um gatilho externo | Futura |
| Operador (terminal) | Verificar saúde do serviço e consultar o log de auditoria | Eventual |

## 3. Escopo

**Entra na Fase 1:** leitura e escrita de eventos de calendário e de lembretes (tarefas) da conta iCloud via CalDAV; token por agente com escopo; log de auditoria consultável; endpoint de saúde; respostas e mensagens em pt-BR; serviço escutando só em `127.0.0.1`.

**Fora de escopo (explícito):** e-mail iCloud, contatos (CardDAV), Fotos, iCloud Drive, Notas e qualquer interface gráfica ou web. Também fora: múltiplas contas Apple, convidados/convites, anexos, notificações push, disponibilidade compartilhada, OAuth e migração para Google (apenas prevista, não entregue).

## 4. Funcionalidades

Legenda de aceite: objetivo e testável, sem detalhe de implementação.

| ID | História | Critério de aceite |
|---|---|---|
| **F1** Listar calendários | Como agente quero ver calendários e listas de lembretes para escolher onde ler e escrever. | Retorna os 4 calendários e a lista "Lembretes" com id estável, nome e tipo (evento ou tarefa), em <2s. Falha da Apple retorna 503 com código e mensagem em pt-BR, sem lista parcial. |
| **F2** Listar agenda por período | Como agente de resumo quero os eventos entre duas datas para montar o dia. | Para um período de 7 dias, cada evento recorrente aparece em todas as datas corretas (RRULE expandida), respeitando exceções (EXDATE) e ocorrências canceladas. Evento de dia inteiro vem com indicação própria. Resultado ordenado por início. Período máximo de 90 dias por chamada (acima disso, 400). |
| **F3** Ler um evento | Como agente quero abrir um evento para responder detalhes ao usuário. | Por id, retorna título, início, fim, dia inteiro, local, notas, calendário, regra de recorrência e id da série. Evento inexistente retorna 404. Nenhuma credencial aparece na resposta. |
| **F4** Criar evento | Como agente de chat quero criar um evento com título, início, fim, calendário, local e notas para registrar um compromisso. | Cria e devolve id; uma leitura de volta confirma os mesmos campos, com tolerância de fuso. Falta de título ou de data retorna 400 com mensagem em pt-BR. A escrita fica no log. |
| **F5** Editar ou mudar horário | Como agente quero alterar campos ou mover o horário de um evento para corrigir um compromisso. | Atualiza só os campos enviados e preserva os demais; leitura confirma o resultado. Mudar uma ocorrência de série exige escopo (uma ocorrência ou série inteira); sem escopo retorna 409 e não altera. O log guarda antes e depois. |
| **F6** Apagar evento (com proteção) | Como agente quero apagar um evento criado por engano, com proteção contra exclusão acidental. | Sem confirmação explícita retorna 400 e não apaga. Com confirmação, apaga e devolve o conteúdo do evento removido. Ocorrência de série exige escopo; sem escopo retorna 409. Toda exclusão vai para o log. |
| **F7** Criar lembrete | Como automação quero criar um lembrete com título, vencimento e lista para não esquecer uma tarefa. | Cria a tarefa e devolve id; leitura de volta confirma título e vencimento. Sem título retorna 400. A escrita fica no log. |
| **F8** Listar lembretes pendentes | Como agente de resumo quero ver os lembretes não concluídos para incluir no dia. | Retorna apenas não concluídos, com título, vencimento (ou "sem data"), lista e id, ordenados por vencimento. Concluídos não aparecem. |
| **F9** Concluir lembrete | Como agente quero marcar um lembrete como concluído quando o usuário avisar. | Marca como concluído com data e hora; leitura confirma e o item some de F8. Repetir a conclusão devolve o mesmo resultado (idempotente). A escrita fica no log. |
| **F10** Saúde do serviço | Como operador quero saber se o serviço e a credencial da Apple estão funcionando. | Retorna status geral, última verificação da credencial e do CalDAV, e versão, em <1s. Nunca expõe senha nem token. Com a Apple indisponível, retorna status degradado e o motivo. |
| **F11** Log de auditoria consultável | Como usuário quero saber quem escreveu o quê na agenda. | Toda escrita (criar, editar, apagar, concluir) gera registro com data/hora, agente, ação, alvo, resultado e resumo antes/depois. Consulta por período e por agente. A consulta não altera dados. Retenção de 90 dias. |
| **F12** Token por agente com escopo | Como usuário quero um token por agente, com escopo, para limitar o dano de um erro. | Token só de leitura recebe 403 ao tentar criar, editar ou apagar. Token inválido ou ausente recebe 401. O token nunca aparece no log nem nas respostas. |

## 5. Requisitos não funcionais (produto)

- **Tempo de resposta:** leitura p95 ≤ 3s; escrita p95 ≤ 4s (inclui ida à Apple); saúde ≤ 1s.
- **Volume:** atende o atual (100 eventos, 4 calendários, 1 lista) e cresce até 1.000 eventos e 500 lembretes sem estourar os alvos acima.
- **Disponibilidade:** serviço local ativo enquanto o servidor estiver ligado; alvo de 99% entre 6h e 23h. Reinício não perde o log.
- **Apple fora do ar:** devolve 503 com código e mensagem em pt-BR; nunca devolve dado parcial ou inventado. Escrita que falha não é repetida automaticamente, para não duplicar.
- **Idioma:** mensagens e erros em pt-BR; datas em ISO 8601 com fuso explícito.
- **Segurança de produto:** escuta apenas em `127.0.0.1`; token obrigatório; credencial da Apple nunca é devolvida por nenhuma resposta.

## 6. Prioridade

| Versão | Conteúdo |
|---|---|
| **v1 (indispensável)** | F1, F2, F3, F4, F7, F8, F9, F10, F11, F12. Cobre o resumo diário e o uso básico no chat. |
| **v1.1** | F5 (editar/mover), F6 (apagar com proteção), paginação e filtros extras do log. |
| **v2** | Múltiplas contas, provedor Google, busca textual, anexos e alertas, convidados, aviso de mudança (webhook), sincronização incremental. |

## 7. Riscos e premissas

| Risco | Impacto | Mitigação de produto |
|---|---|---|
| Expansão de recorrência errada (fuso, dia da semana, fim da série) | Resumo mostra compromisso em hora ou dia errado | Casos de teste com regras reais; exibir a regra original junto da ocorrência |
| Endpoint da Apple recusa filtro por data, obrigando baixar tudo | Latência cresce com o volume | Limite de 90 dias por consulta e alerta quando o volume subir |
| Senha de app revogada ou trocada | Serviço para de ler e escrever | Saúde detecta e avisa, sem expor a credencial |
| Exclusão acidental de compromisso real | Perda de dado | Confirmação explícita, escopo obrigatório em série e conteúdo apagado no log |
| Fuso do usuário diferente do servidor | Horário deslocado | Fuso explícito por requisição, com padrão definido (ver D1) |
| Limite de escrita da Apple desconhecido | Falha intermitente em criação | Sem repetição automática; erro claro para o agente decidir |
| Shard do iCloud muda | Serviço aponta para lugar errado | Descoberta dinâmica do shard (responsabilidade da arquitetura) |

**Premissas:** uma única conta Apple; agentes consumidores são confiáveis e rodam no mesmo host; a senha de app existe e é estável; o servidor fica ligado; o volume permanece pequeno.

## 8. Decisões propostas (o usuário confirma)

1. **D1 - Fuso padrão:** usar `America/Sao_Paulo` quando a requisição não informar fuso. Confirmar o fuso correto.
2. **D2 - Evento recorrente:** editar ou apagar exige escolher "esta ocorrência" ou "série inteira"; sem escolha, bloqueia. A exclusão é definitiva (CalDAV não tem lixeira). Confirmar.
3. **D3 - Dono dos tokens:** emissão e rotação de tokens ficam com o usuário (ou o Líder), com escopos leitura, escrita e exclusão. Confirmar quem emite.
4. **D4 - Janela de consulta:** período máximo de 90 dias por chamada de agenda. Confirmar se precisa de janela maior.
5. **D5 - Retenção do log:** 90 dias de auditoria. Confirmar o prazo.
