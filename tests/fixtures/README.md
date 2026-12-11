# Fixtures `.ics` (INI-6)

Material de teste anonimizado: título e local genéricos, `UID` inventado
(`qa-fixture-*`), nenhum e-mail, nome ou endereço real. Todas as linhas usam
CRLF, como um `.ics` real.

O teste `tests/test_fixtures.py` carrega cada arquivo com `icalendar` e expande
com `recurring-ical-events` na janela 2020-01-01 a 2035-01-01 (UTC). Se uma
fixture for editada e a contagem mudar, o teste quebra: é a trava contra
fixture podre.

| Arquivo | Conteúdo | O que prova / qual bug pega | VEVENT | VTIMEZONE | Ocorrências |
|---|---|---|---|---|---|
| `simples_com_tzid_sao_paulo.ics` | Evento único 10/03/2026 09:00 `America/Sao_Paulo` | `TZID` precisa virar offset -03:00 e 12:00Z; parser que ignora `TZID` erra a hora | 1 | 0 | 1 |
| `dia_inteiro.ics` | `DTSTART;VALUE=DATE`, `DTEND` no dia seguinte | Dia inteiro deve voltar como `date`, não `datetime` meia-noite; bug clássico de ganhar 1 dia | 1 | 0 | 1 |
| `diario_10_ocorrencias.ics` | `FREQ=DAILY;COUNT=10` | Expansão de série diária e respeito ao `COUNT` (nem 9, nem 11) | 1 | 0 | 10 |
| `semanal_byday_mo_we_fr.ics` | `FREQ=WEEKLY;BYDAY=MO,WE,FR;COUNT=9` | `BYDAY` com três dias precisa gerar 9 ocorrências, não 1 por semana | 1 | 0 | 9 |
| `mensal_dia_31.ics` | `FREQ=MONTHLY;BYMONTHDAY=31;COUNT=6` | Mês sem dia 31 (fevereiro, abril) não pode "vazar" para o dia 28/30 nem sumir a série | 1 | 0 | 6 |
| `anual_29_fevereiro.ics` | `FREQ=YEARLY` em 29/02 desde 2024 | Só ocorre em ano bissexto (2024, 2028, 2032); bug de rolar para 28/02 | 1 | 0 | 3 |
| `serie_semanal_com_exdate.ics` | Semanal `COUNT=6` + `EXDATE` da 3ª | `EXDATE` remove exatamente uma ocorrência (6 vira 5) | 1 | 0 | 5 |
| `serie_semanal_com_override.ics` | Semanal `COUNT=4` + `RECURRENCE-ID` remarcando 16/03 para 15:00 | Override substitui a ocorrência original, sem duplicar e sem perder o horário novo | 2 | 0 | 4 |
| `serie_semanal_com_ocorrencia_cancelada.ics` | Semanal `COUNT=3` + override com `STATUS:CANCELLED` | A biblioteca devolve a ocorrência cancelada; a API precisa filtrá-la. Sem filtro, evento cancelado aparece na agenda | 2 | 0 | 3 (2 válidas) |
| `vtimezone_europa_berlim.ics` | `VTIMEZONE` `Europe/Berlin` + evento 15/07/2026 09:00 | Conversão de fuso europeu: 09:00 CEST = 07:00Z; parser que fixa UTC erra | 1 | 1 | 1 |
| `titulo_com_escaping.ics` | `SUMMARY`/`LOCATION` com `\,` `\;` `\\` e acentos | Escape RFC 5545 precisa ser desfeito: `Reunião de teste, pauta; revisão \ final` | 1 | 0 | 1 |
| `descricao_com_quebra_de_linha.ics` | `DESCRIPTION` com `\n` escapado | `\n` literal vira quebra de linha real, não texto com barra invertida | 1 | 0 | 1 |
| `serie_semanal_europa_atravessa_dst.ics` | Semanal 4x às 09:00 `Europe/Berlin`, de 23/03 a 13/04/2026 | Atravessa o horário de verão: hora local fica 09:00 e o offset muda de +01:00 para +02:00 | 1 | 1 | 4 |
| `diario_until_inclusivo.ics` | Diário com `UNTIL=20260205T120000Z`, igual a 09:00 local | `UNTIL` é inclusivo na RFC 5545: a ocorrência de 05/02 entra (5 no total) | 1 | 0 | 5 |
| `semanal_intervalo_2_byday.ics` | `FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;COUNT=6` | `INTERVAL=2` pula uma semana inteira entre os pares, sem perder o `BYDAY` | 1 | 0 | 6 |
| `semanal_until_utc_outro_fuso.ics` | Semanal `Europe/Berlin` com `UNTIL=20260406T070000Z` | `UNTIL` com `Z` compara em UTC e inclui a ocorrência de 06/04 (3 no total) | 1 | 1 | 3 |
| `diario_sem_fim.ics` | `FREQ=DAILY` sem `COUNT` nem `UNTIL` | Série sem fim para na janela consultada, sem laço infinito e sem truncar | 1 | 0 | 90 (01/01 a 31/03/2026) |
| `regra_bysetpos.ics` | `FREQ=MONTHLY;BYDAY=MO;BYSETPOS=1` | Regra fora do ADR-004: expansão deve recusar com 422 `RRULE_NAO_SUPORTADA` e `details` | 1 | 0 | — (recusada) |
