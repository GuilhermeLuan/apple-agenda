"""Testes de contrato da v1.1: PATCH/DELETE de eventos (F5/F6) e aliases."""

from __future__ import annotations

import unittest

from icalendar import Calendar

from agenda.caldav import (
    AppleIndisponivel,
    ConfirmacaoPendente,
    PrecondicaoFalhou,
)
from tests.test_http_v1 import (
    H_LEMBRETES,
    H_PESSOAL,
    V1Base,
    fixture,
    ics_evento,
    ics_lembrete,
)


def _eventos_do_raw(raw: bytes) -> list:
    return list(Calendar.from_ical(raw).walk("VEVENT"))


class V11Base(V1Base):
    allow_delete = True

    def setUp(self) -> None:
        super().setUp()
        self.cals = self.semear_calendarios()
        self.cal_pessoal = self.cals["Pessoal"]

    def patch(self, caminho: str, **kw):
        self.servidor.limiter.reset()
        return self.req("PATCH", caminho, **kw)

    def delete(self, caminho: str, **kw):
        self.servidor.limiter.reset()
        return self.req("DELETE", caminho, **kw)

    def raw_pessoal(self, nome: str) -> bytes:
        return self.apple.recursos[H_PESSOAL][H_PESSOAL + nome][1]

    def emitir_apagador(self) -> str:
        return self.emitir(
            "apagador",
            ("events:pessoal:read", "events:pessoal:delete"),
        )


class EventosPatchTest(V11Base):
    def _evento_unico(self, **kw):
        raw = ics_evento(
            "evt-unico-1",
            titulo="Reunião original",
            inicio="20261215T170000Z",
            fim="20261215T180000Z",
            extracao=(
                "LOCATION:Sala 2\r\nDESCRIPTION:Levar contrato.\r\n"
                "X-CUSTOM:manter"
            ),
            **kw,
        )
        self.apple.seed(H_PESSOAL, "unico.ics", raw)
        dados = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-12-15", "to": "2026-12-15"},
            )
        )
        return dados["items"][0]

    def test_patch_so_titulo_preserva_resto_e_audita(self) -> None:
        item = self._evento_unico()
        r = self.patch(
            f"/v1/events/{item['id']}",
            json_body={"title": "Título novo"},
            headers={"If-Match": item["revision"]},
        )
        data = self.assert_ok(r)
        self.assertEqual(data["title"], "Título novo")
        self.assertEqual(data["start"], item["start"])
        self.assertEqual(data["end"], item["end"])
        self.assertEqual(data["location"], "Sala 2")
        self.assertEqual(data["notes"], "Levar contrato.")
        self.assertNotEqual(data["revision"], item["revision"])
        self.assertEqual(self.apple.puts, 1)

        lido = self.assert_ok(self.req("GET", f"/v1/events/{item['id']}"))
        self.assertEqual(lido["title"], "Título novo")
        self.assertEqual(lido["location"], "Sala 2")

        ve = _eventos_do_raw(self.raw_pessoal("unico.ics"))[0]
        self.assertEqual(int(ve.get("SEQUENCE")), 1)
        self.assertIsNotNone(ve.get("LAST-MODIFIED"))
        self.assertEqual(str(ve.get("X-CUSTOM")), "manter")

        linha = self.conn.execute(
            "SELECT * FROM audit_log WHERE acao='event.update' AND categoria='escrita'"
        ).fetchone()
        self.assertIsNotNone(linha)
        self.assertEqual(linha["resultado"], "success")
        self.assertEqual(linha["http_status"], 200)
        self.assertEqual(linha["agente"], "teste")
        self.assertIn("Reunião original", linha["antes"])
        self.assertIn("Título novo", linha["depois"])

    def test_patch_exige_if_match_e_etag_atual(self) -> None:
        item = self._evento_unico()
        r = self.patch(
            f"/v1/events/{item['id']}", json_body={"title": "X"}
        )
        self.assert_erro(r, "PRECONDICAO_NECESSARIA", 428)
        r = self.patch(
            f"/v1/events/{item['id']}",
            json_body={"title": "X"},
            headers={"If-Match": '"etag-errado"'},
        )
        erro = self.assert_erro(r, "PRECONDICAO_FALHOU", 412)
        self.assertEqual(erro["details"]["motivo"], "etag")
        self.assertEqual(self.apple.puts, 0)

    def test_patch_validacoes_imutaveis_e_escopo(self) -> None:
        item = self._evento_unico()
        url = f"/v1/events/{item['id']}"
        if_match = {"If-Match": item["revision"]}

        for corpo in (
            {},
            {"uid": "outro"},
            {"calendar_id": self.cal_pessoal},
            {"campo_extra": 1},
            {"title": "  "},
            {"start": "2026-12-15T20:00:00Z"},
        ):
            r = self.patch(url, json_body=corpo, headers=if_match)
            self.assertEqual(r.status, 400, (corpo, r.body))
            self.assertFalse(r.json["ok"])
        r = self.patch(
            url, json_body={"title": "X"}, params={"scope": "foo"}, headers=if_match
        )
        self.assert_erro(r, "VALIDACAO_FALHOU", 400)
        self.assert_erro(
            self.patch(
                url,
                json_body={"timezone": "Marte/Olympus"},
                headers=if_match,
            ),
            "FUSO_INVALIDO",
            422,
        )
        só_tz = self.assert_ok(
            self.patch(
                url,
                json_body={"timezone": "America/New_York"},
                headers=if_match,
            )
        )
        self.assertEqual(só_tz["timezone"], "America/New_York")
        self.assertEqual(só_tz["start_local"], "2026-12-15T12:00:00-05:00")

        leitura = self.emitir("leitura", ("events:pessoal:read",))
        self.assert_erro(
            self.patch(
                url, token=leitura, json_body={"title": "X"}, headers=if_match
            ),
            "ESCOPO_INSUFICIENTE",
            403,
        )
        outro = self.emitir("outro-update", ("events:trabalho:update",))
        self.assert_erro(
            self.patch(
                url, token=outro, json_body={"title": "X"}, headers=if_match
            ),
            "EVENTO_NAO_ENCONTRADO",
            404,
        )
        self.assertEqual(self.apple.puts, 0)

    def test_patch_recorrente_scope_e_series_preserva_override(self) -> None:
        self.apple.seed(
            H_PESSOAL, "serie.ics", fixture("serie_semanal_com_override")
        )
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        self.assertEqual(lista["count"], 4)
        alvo = lista["items"][0]
        mestre_id = alvo["recurrence"]["series_id"]
        mestre = self.assert_ok(self.req("GET", f"/v1/events/{mestre_id}"))

        self.assert_erro(
            self.patch(
                f"/v1/events/{mestre_id}",
                json_body={"title": "Sem scope"},
                headers={"If-Match": mestre["revision"]},
            ),
            "ESCOPO_OCORRENCIA_OBRIGATORIO",
            409,
        )
        self.assert_erro(
            self.patch(
                f"/v1/events/{alvo['id']}",
                json_body={"title": "series em ocorrencia"},
                params={"scope": "series"},
                headers={"If-Match": alvo["revision"]},
            ),
            "VALIDACAO_FALHOU",
            400,
        )
        self.assert_erro(
            self.patch(
                f"/v1/events/{mestre_id}",
                json_body={"title": "occurrence em mestre"},
                params={"scope": "occurrence"},
                headers={"If-Match": mestre["revision"]},
            ),
            "VALIDACAO_FALHOU",
            400,
        )
        erro = self.assert_erro(
            self.patch(
                f"/v1/events/{mestre_id}",
                json_body={"recurrence": None},
                params={"scope": "series"},
                headers={"If-Match": mestre["revision"]},
            ),
            "EDICAO_BLOQUEADA",
            409,
        )
        self.assertEqual(erro["details"]["motivo"], "serie")
        self.assertEqual(self.apple.puts, 0)

        r = self.patch(
            f"/v1/events/{mestre_id}",
            json_body={"title": "Série renomeada"},
            params={"scope": "series"},
            headers={"If-Match": mestre["revision"]},
        )
        data = self.assert_ok(r)
        self.assertEqual(data["id"], mestre_id)
        self.assertEqual(data["title"], "Série renomeada")
        self.assertIsNone(data["recurrence"]["occurrence_id"])
        self.assertEqual(data["recurrence"]["rule"], "FREQ=WEEKLY;COUNT=4")

        depois = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        self.assertEqual(depois["count"], 4)
        por_inicio = {i["start"]: i for i in depois["items"]}
        self.assertEqual(
            por_inicio["2026-03-16T18:00:00Z"]["title"],
            "Reunião de teste remarcada",
        )
        self.assertEqual(
            por_inicio["2026-03-09T13:00:00Z"]["title"], "Série renomeada"
        )
        raw_novo = self.raw_pessoal("serie.ics")
        self.assertEqual(len(_eventos_do_raw(raw_novo)), 2)
        self.assertIn(b"RECURRENCE-ID", raw_novo)

    def test_patch_ocorrencia_cria_e_atualiza_override(self) -> None:
        self.apple.seed(
            H_PESSOAL, "serie.ics", fixture("serie_semanal_com_override")
        )
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        base = next(
            i for i in lista["items"] if i["start"] == "2026-03-09T13:00:00Z"
        )
        r = self.patch(
            f"/v1/events/{base['id']}",
            json_body={
                "title": "Ocorrência só desta semana",
                "start": "2026-03-09T15:00:00-03:00",
                "end": "2026-03-09T16:00:00-03:00",
            },
            params={"scope": "occurrence"},
            headers={"If-Match": base["revision"]},
        )
        data = self.assert_ok(r)
        self.assertEqual(data["id"], base["id"])
        self.assertEqual(data["title"], "Ocorrência só desta semana")
        self.assertEqual(data["start"], "2026-03-09T18:00:00Z")
        self.assertEqual(
            data["recurrence"]["series_id"], base["recurrence"]["series_id"]
        )
        self.assertEqual(len(_eventos_do_raw(self.raw_pessoal("serie.ics"))), 3)

        # atualiza um override existente (16/03) sem tocar no mestre
        meio = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        remarcada = next(
            i for i in meio["items"] if i["start"] == "2026-03-16T18:00:00Z"
        )
        r2 = self.patch(
            f"/v1/events/{remarcada['id']}",
            json_body={"location": "Sala nova"},
            params={"scope": "occurrence"},
            headers={"If-Match": remarcada["revision"]},
        )
        data2 = self.assert_ok(r2)
        self.assertEqual(data2["title"], "Reunião de teste remarcada")
        self.assertEqual(data2["location"], "Sala nova")
        self.assertEqual(len(_eventos_do_raw(self.raw_pessoal("serie.ics"))), 3)

        atual = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        base_atual = next(i for i in atual["items"] if i["id"] == base["id"])
        # ocorrência que não existe
        inexistente = f"{base['recurrence']['series_id']}_20261231T130000Z"
        self.assert_erro(
            self.patch(
                f"/v1/events/{inexistente}",
                json_body={"title": "X"},
                params={"scope": "occurrence"},
                headers={"If-Match": base_atual["revision"]},
            ),
            "EVENTO_NAO_ENCONTRADO",
            404,
        )
        # recurrence não pode ser alterado em occurrence
        self.assert_erro(
            self.patch(
                f"/v1/events/{base['id']}",
                json_body={"recurrence": {"rule": "FREQ=DAILY"}},
                params={"scope": "occurrence"},
                headers={"If-Match": base_atual["revision"]},
            ),
            "VALIDACAO_FALHOU",
            400,
        )

        linhas = list(
            self.conn.execute(
                "SELECT antes, depois, resultado FROM audit_log "
                "WHERE acao='event.update' ORDER BY audit_id"
            )
        )
        self.assertEqual(len(linhas), 2)
        self.assertTrue(all(linha["resultado"] == "success" for linha in linhas))
        self.assertIsNotNone(linhas[0]["antes"])
        self.assertIsNotNone(linhas[0]["depois"])

    def test_patch_ocorrencia_primeira_da_serie(self) -> None:
        self.apple.seed(
            H_PESSOAL, "serie.ics", fixture("serie_semanal_com_exdate")
        )
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-02-01", "to": "2026-03-31"},
            )
        )
        self.assertEqual(lista["count"], 5)
        primeira = lista["items"][0]
        data = self.assert_ok(
            self.patch(
                f"/v1/events/{primeira['id']}",
                json_body={"title": "Primeira só nesta semana"},
                params={"scope": "occurrence"},
                headers={"If-Match": primeira["revision"]},
            )
        )
        self.assertEqual(data["title"], "Primeira só nesta semana")
        self.assertEqual(data["start"], primeira["start"])
        depois = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-02-01", "to": "2026-03-31"},
            )
        )
        self.assertEqual(depois["count"], 5)
        self.assertEqual(
            next(i for i in depois["items"] if i["id"] == primeira["id"])["title"],
            "Primeira só nesta semana",
        )

    def test_patch_serie_remove_recorrencia_sem_override(self) -> None:
        raw = ics_evento(
            "evt-serie-simples",
            rrule="FREQ=WEEKLY;COUNT=3",
            inicio="20261215T170000Z",
            fim="20261215T180000Z",
        )
        self.apple.seed(H_PESSOAL, "simples.ics", raw)
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-12-01", "to": "2026-12-31"},
            )
        )
        mestre_id = lista["items"][0]["recurrence"]["series_id"]
        mestre = self.assert_ok(self.req("GET", f"/v1/events/{mestre_id}"))
        data = self.assert_ok(
            self.patch(
                f"/v1/events/{mestre_id}",
                json_body={"recurrence": None, "title": "Agora único"},
                params={"scope": "series"},
                headers={"If-Match": mestre["revision"]},
            )
        )
        self.assertEqual(data["title"], "Agora único")
        self.assertIsNone(data["recurrence"])
        self.assertNotIn(b"RRULE", self.raw_pessoal("simples.ics"))
        depois = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-12-01", "to": "2026-12-31"},
            )
        )
        self.assertEqual(depois["count"], 1)

    def test_patch_dia_inteiro_e_all_day(self) -> None:
        item = self._evento_unico()
        data = self.assert_ok(
            self.patch(
                f"/v1/events/{item['id']}",
                json_body={
                    "all_day": True,
                    "start": "2026-12-20",
                    "end": "2026-12-21",
                },
                headers={"If-Match": item["revision"]},
            )
        )
        self.assertTrue(data["all_day"])
        self.assertEqual(data["start"], "2026-12-20")
        self.assertEqual(data["end"], "2026-12-21")
        self.assert_erro(
            self.patch(
                f"/v1/events/{item['id']}",
                json_body={"all_day": False},
                headers={"If-Match": data["revision"]},
            ),
            "VALIDACAO_FALHOU",
            400,
        )

    def test_patch_bloqueia_convidados_e_anexo(self) -> None:
        for indice, (prop, motivo) in enumerate(
            (
                ("ATTENDEE:mailto:convidado@example.com", "convidados"),
                ("ORGANIZER:mailto:dono@example.com", "convidados"),
                ("ATTACH;VALUE=URI:https://example.com/a.pdf", "propriedade"),
            )
        ):
            self.apple.recursos[H_PESSOAL].clear()
            self.conn.execute("DELETE FROM resources")
            self.conn.execute(
                "UPDATE calendars SET sincronizado_em = '1970-01-01T00:00:00Z'"
            )
            raw = ics_evento(
                f"evt-bloqueio-{indice}", extracao=prop
            )
            self.apple.seed(H_PESSOAL, f"bloqueio-{indice}.ics", raw)
            item = self.assert_ok(
                self.req(
                    "GET",
                    "/v1/events",
                    params={"from": "2026-12-15", "to": "2026-12-15"},
                )
            )["items"][0]
            erro = self.assert_erro(
                self.patch(
                    f"/v1/events/{item['id']}",
                    json_body={"title": "X"},
                    headers={"If-Match": item["revision"]},
                ),
                "EDICAO_BLOQUEADA",
                409,
            )
            self.assertEqual(erro["details"]["motivo"], motivo)
        self.assertEqual(self.apple.puts, 0)

    def test_patch_apple_412_pendente_e_indisponivel(self) -> None:
        item = self._evento_unico()
        url = f"/v1/events/{item['id']}"
        headers = {"If-Match": item["revision"]}
        self.apple.erro_put = PrecondicaoFalhou()
        erro = self.assert_erro(
            self.patch(url, json_body={"title": "X"}, headers=headers),
            "PRECONDICAO_FALHOU",
            412,
        )
        self.assertEqual(erro["details"]["motivo"], "etag")
        linha = self.conn.execute(
            "SELECT resultado, http_status FROM audit_log "
            "WHERE acao='event.update' ORDER BY audit_id DESC"
        ).fetchone()
        self.assertEqual(linha["resultado"], "failed")
        self.assertEqual(linha["http_status"], 412)

        self.apple.erro_put = ConfirmacaoPendente()
        erro = self.assert_erro(
            self.patch(url, json_body={"title": "Y"}, headers=headers),
            "CONFIRMACAO_PENDENTE",
            503,
        )
        self.assertEqual(erro["details"]["id"], item["id"])
        self.assertEqual(erro["details"]["uid"], item["uid"])
        linha = self.conn.execute(
            "SELECT resultado FROM audit_log WHERE acao='event.update' "
            "ORDER BY audit_id DESC"
        ).fetchone()
        self.assertEqual(linha["resultado"], "unknown")

        self.apple.erro_put = AppleIndisponivel()
        self.assert_erro(
            self.patch(url, json_body={"title": "Z"}, headers=headers),
            "APPLE_INDISPONIVEL",
            503,
        )


class EventosDeleteTest(V11Base):
    def _evento_unico(self, uid: str = "evt-del-1", **kw):
        raw = ics_evento(uid, titulo="Evento para apagar", **kw)
        self.apple.seed(H_PESSOAL, f"{uid}.ics", raw)
        dados = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-12-15", "to": "2026-12-15"},
            )
        )
        return dados["items"][0]

    def test_delete_unico_200_audita_e_some(self) -> None:
        item = self._evento_unico()
        token = self.emitir_apagador()
        r = self.delete(
            f"/v1/events/{item['id']}",
            token=token,
            json_body={"confirm_uid": item["uid"]},
            headers={"If-Match": item["revision"]},
        )
        data = self.assert_ok(r)
        self.assertEqual(data["deleted"]["id"], item["id"])
        self.assertEqual(data["deleted"]["title"], item["title"])
        self.assertEqual(data["overrides"], [])
        self.assertEqual(self.apple.deletes, 1)

        self.assert_erro(
            self.req("GET", f"/v1/events/{item['id']}"),
            "EVENTO_NAO_ENCONTRADO",
            404,
        )
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-12-15", "to": "2026-12-15"},
            )
        )
        self.assertEqual(lista["count"], 0)

        linha = self.conn.execute(
            "SELECT * FROM audit_log WHERE acao='event.delete' AND categoria='escrita'"
        ).fetchone()
        self.assertIsNotNone(linha)
        self.assertEqual(linha["resultado"], "success")
        self.assertEqual(linha["http_status"], 200)
        self.assertIn("Evento para apagar", linha["antes"])
        self.assertIsNone(linha["depois"])

    def test_delete_atrito_sem_if_match_confirm_escopo(self) -> None:
        item = self._evento_unico()
        token = self.emitir_apagador()
        url = f"/v1/events/{item['id']}"

        self.assert_erro(
            self.delete(
                url, token=token, json_body={"confirm_uid": item["uid"]}
            ),
            "PRECONDICAO_NECESSARIA",
            428,
        )
        self.assert_erro(
            self.delete(
                url,
                token=token,
                json_body={"confirm_uid": item["uid"]},
                headers={"If-Match": '"errado"'},
            ),
            "PRECONDICAO_FALHOU",
            412,
        )
        self.assert_erro(
            self.delete(
                url,
                token=token,
                json_body={},
                headers={"If-Match": item["revision"]},
            ),
            "CONFIRMACAO_OBRIGATORIA",
            400,
        )
        erro = self.assert_erro(
            self.delete(
                url,
                token=token,
                json_body={"confirm_uid": "outro"},
                headers={"If-Match": item["revision"]},
            ),
            "CONFIRMACAO_OBRIGATORIA",
            400,
        )
        self.assertEqual(
            erro["details"], {"campo": "confirm_uid", "motivo": "diferente"}
        )
        self.assert_erro(
            self.delete(
                url,
                token=token,
                json_body={"confirm_uid": item["uid"], "extra": 1},
                headers={"If-Match": item["revision"]},
            ),
            "VALIDACAO_FALHOU",
            400,
        )
        leitura = self.emitir("leitura", ("events:pessoal:read",))
        self.assert_erro(
            self.delete(
                url,
                token=leitura,
                json_body={"confirm_uid": item["uid"]},
                headers={"If-Match": item["revision"]},
            ),
            "ESCOPO_INSUFICIENTE",
            403,
        )
        so_delete = self.emitir("so-delete", ("events:pessoal:delete",))
        self.assert_erro(
            self.delete(
                url,
                token=so_delete,
                json_body={"confirm_uid": item["uid"]},
                headers={"If-Match": item["revision"]},
            ),
            "ESCOPO_INSUFICIENTE",
            403,
        )
        self.assertEqual(self.apple.deletes, 0)

    def test_delete_series_apaga_mestre_e_overrides(self) -> None:
        self.apple.seed(
            H_PESSOAL, "serie.ics", fixture("serie_semanal_com_override")
        )
        token = self.emitir_apagador()
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        primeiro = lista["items"][0]
        mestre_id = primeiro["recurrence"]["series_id"]
        mestre = self.assert_ok(self.req("GET", f"/v1/events/{mestre_id}"))

        self.assert_erro(
            self.delete(
                f"/v1/events/{mestre_id}",
                token=token,
                json_body={"confirm_uid": mestre["uid"]},
                headers={"If-Match": mestre["revision"]},
            ),
            "ESCOPO_OCORRENCIA_OBRIGATORIO",
            409,
        )

        data = self.assert_ok(
            self.delete(
                f"/v1/events/{mestre_id}",
                token=token,
                json_body={"confirm_uid": mestre["uid"]},
                params={"scope": "series"},
                headers={"If-Match": mestre["revision"]},
            )
        )
        self.assertEqual(data["deleted"]["id"], mestre_id)
        self.assertEqual(len(data["overrides"]), 1)
        self.assertEqual(
            data["overrides"][0]["title"], "Reunião de teste remarcada"
        )
        self.assertEqual(self.apple.deletes, 1)
        self.assertNotIn("serie.ics", self.apple.recursos[H_PESSOAL])
        linha = self.conn.execute(
            "SELECT antes FROM audit_log WHERE acao='event.delete' "
            "ORDER BY audit_id DESC"
        ).fetchone()
        self.assertIn("remarcada", linha["antes"])
        self.assert_erro(
            self.req("GET", f"/v1/events/{mestre_id}"),
            "EVENTO_NAO_ENCONTRADO",
            404,
        )

    def test_delete_ocorrencia_base_adiciona_exdate(self) -> None:
        self.apple.seed(
            H_PESSOAL, "serie.ics", fixture("serie_semanal_com_override")
        )
        token = self.emitir_apagador()
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        self.assertEqual(lista["count"], 4)
        alvo = next(
            i for i in lista["items"] if i["start"] == "2026-03-09T13:00:00Z"
        )
        data = self.assert_ok(
            self.delete(
                f"/v1/events/{alvo['id']}",
                token=token,
                json_body={"confirm_uid": alvo["uid"]},
                params={"scope": "occurrence"},
                headers={"If-Match": alvo["revision"]},
            )
        )
        self.assertEqual(data["deleted"]["id"], alvo["id"])
        self.assertEqual(data["overrides"], [])
        self.assertEqual(self.apple.deletes, 0)  # ocorrência usa PUT com If-Match
        self.assertEqual(self.apple.puts, 1)
        self.assertIn(b"EXDATE", self.raw_pessoal("serie.ics"))
        depois = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        self.assertEqual(depois["count"], 3)
        self.assertNotIn(alvo["id"], [i["id"] for i in depois["items"]])
        remarcada = next(
            i for i in depois["items"] if i["start"] == "2026-03-16T18:00:00Z"
        )
        self.assertEqual(remarcada["title"], "Reunião de teste remarcada")
        self.assert_erro(
            self.req("GET", f"/v1/events/{alvo['id']}"),
            "EVENTO_NAO_ENCONTRADO",
            404,
        )

    def test_delete_ocorrencia_com_override_evita_fantasma(self) -> None:
        self.apple.seed(
            H_PESSOAL, "serie.ics", fixture("serie_semanal_com_override")
        )
        token = self.emitir_apagador()
        lista = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        alvo = next(
            i for i in lista["items"] if i["start"] == "2026-03-16T18:00:00Z"
        )
        data = self.assert_ok(
            self.delete(
                f"/v1/events/{alvo['id']}",
                token=token,
                json_body={"confirm_uid": alvo["uid"]},
                params={"scope": "occurrence"},
                headers={"If-Match": alvo["revision"]},
            )
        )
        self.assertEqual(data["deleted"]["id"], alvo["id"])
        self.assertEqual(data["deleted"]["title"], "Reunião de teste remarcada")
        self.assertEqual(
            len(_eventos_do_raw(self.raw_pessoal("serie.ics"))), 1
        )
        self.assertIn(b"EXDATE", self.raw_pessoal("serie.ics"))
        depois = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-03-01", "to": "2026-03-31"},
            )
        )
        self.assertEqual(depois["count"], 3)
        self.assertNotIn(alvo["id"], [i["id"] for i in depois["items"]])
        # não reaparece a ocorrência original de 16/03 após remover o override
        self.assertNotIn(
            "2026-03-16T13:00:00Z", [i["start"] for i in depois["items"]]
        )

    def test_delete_bloqueia_convidados_e_anexo(self) -> None:
        token = self.emitir_apagador()
        for indice, (prop, motivo) in enumerate(
            (
                ("ATTENDEE:mailto:convidado@example.com", "convidados"),
                ("ATTACH;VALUE=URI:https://example.com/a.pdf", "propriedade"),
            )
        ):
            self.apple.recursos[H_PESSOAL].clear()
            self.conn.execute("DELETE FROM resources")
            self.conn.execute(
                "UPDATE calendars SET sincronizado_em = '1970-01-01T00:00:00Z'"
            )
            self.apple.seed(
                H_PESSOAL,
                f"bloqueio-del-{indice}.ics",
                ics_evento(f"evt-bloqueio-del-{indice}", extracao=prop),
            )
            item = self.assert_ok(
                self.req(
                    "GET",
                    "/v1/events",
                    params={"from": "2026-12-15", "to": "2026-12-15"},
                )
            )["items"][0]
            erro = self.assert_erro(
                self.delete(
                    f"/v1/events/{item['id']}",
                    token=token,
                    json_body={"confirm_uid": item["uid"]},
                    headers={"If-Match": item["revision"]},
                ),
                "EDICAO_BLOQUEADA",
                409,
            )
            self.assertEqual(erro["details"]["motivo"], motivo)
        self.assertEqual(self.apple.deletes, 0)

    def test_delete_apple_412_pendente_e_404(self) -> None:
        item = self._evento_unico()
        token = self.emitir_apagador()
        url = f"/v1/events/{item['id']}"
        headers = {"If-Match": item["revision"]}
        corpo = {"confirm_uid": item["uid"]}

        self.apple.erro_delete = PrecondicaoFalhou()
        self.assert_erro(
            self.delete(url, token=token, json_body=corpo, headers=headers),
            "PRECONDICAO_FALHOU",
            412,
        )
        linha = self.conn.execute(
            "SELECT resultado FROM audit_log WHERE acao='event.delete' "
            "ORDER BY audit_id DESC"
        ).fetchone()
        self.assertEqual(linha["resultado"], "failed")

        self.apple.erro_delete = ConfirmacaoPendente()
        erro = self.assert_erro(
            self.delete(url, token=token, json_body=corpo, headers=headers),
            "CONFIRMACAO_PENDENTE",
            503,
        )
        self.assertEqual(erro["details"]["id"], item["id"])
        self.assertEqual(erro["details"]["uid"], item["uid"])
        linha = self.conn.execute(
            "SELECT resultado FROM audit_log WHERE acao='event.delete' "
            "ORDER BY audit_id DESC"
        ).fetchone()
        self.assertEqual(linha["resultado"], "unknown")

        self.apple.erro_delete = None
        self.apple.recursos[H_PESSOAL].clear()
        self.assert_erro(
            self.delete(url, token=token, json_body=corpo, headers=headers),
            "EVENTO_NAO_ENCONTRADO",
            404,
        )

    def test_delete_limite_proprio_e_rota_de_lote_405(self) -> None:
        token = self.emitir_apagador()
        for n in range(3):
            self.apple.seed(
                H_PESSOAL,
                f"rate-{n}.ics",
                ics_evento(f"evt-rate-{n}", titulo=f"Evento {n}"),
            )
        dados = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-12-15", "to": "2026-12-15"},
            )
        )
        itens = dados["items"]
        # sem reset entre chamadas: burst do delete é 2
        for item in itens[:2]:
            self.assert_ok(
                self.req(
                    "DELETE",
                    f"/v1/events/{item['id']}",
                    token=token,
                    json_body={"confirm_uid": item["uid"]},
                    headers={"If-Match": item["revision"]},
                )
            )
        ultima = self.req(
            "DELETE",
            f"/v1/events/{itens[2]['id']}",
            token=token,
            json_body={"confirm_uid": itens[2]["uid"]},
            headers={"If-Match": itens[2]["revision"]},
        )
        self.assert_erro(ultima, "LIMITE_REQUISICOES", 429)
        self.assertIn("retry-after", ultima.headers)
        self.assertEqual(ultima.headers.get("x-ratelimit-remaining"), "0")

        lote = self.delete("/v1/events", token=token, json_body={})
        self.assert_erro(lote, "METODO_NAO_PERMITIDO", 405)


class DeleteDesligadoTest(V1Base):
    allow_delete = False

    def test_delete_com_flag_desligada_403(self) -> None:
        self.semear_calendarios()
        self.apple.seed(H_PESSOAL, "unico.ics", ics_evento("evt-1"))
        item = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                params={"from": "2026-12-15", "to": "2026-12-15"},
            )
        )["items"][0]
        token = self.emitir(
            "apagador", ("events:pessoal:read", "events:pessoal:delete")
        )
        self.assert_erro(
            self.req(
                "DELETE",
                f"/v1/events/{item['id']}",
                token=token,
                json_body={"confirm_uid": item["uid"]},
                headers={"If-Match": item["revision"]},
            ),
            "ESCOPO_INSUFICIENTE",
            403,
        )
        self.assertEqual(self.apple.deletes, 0)


class AliasesConfigTest(V1Base):
    aliases = {
        "pessoal": "Minha Agenda",
        "trabalho": "Trabalho",
        "faculdade": "Faculdade",
        "estudos": "Estudos",
        "lembretes": "Lembretes ⚠️",
    }

    def setUp(self) -> None:
        super().setUp()
        from agenda.caldav import CalendarioRemoto

        self.apple.calendars = [
            CalendarioRemoto(H_PESSOAL, "Minha Agenda", "calendar", "#1E90FF", False),
            CalendarioRemoto("/calendarios/trabalho/", "Trabalho", "calendar", "#FF0000", False),
            CalendarioRemoto(H_LEMBRETES, "Lembretes ⚠️", "reminders", None, False),
        ]

    def test_alias_trocado_aparece_e_lembretes_funciona(self) -> None:
        self.apple.seed(
            H_PESSOAL,
            "e.ics",
            ics_evento(
                "evt-alias-1",
                inicio="20261215T170000Z",
                fim="20261215T180000Z",
                titulo="Na agenda renomeada",
            ),
        )
        self.apple.seed(
            H_LEMBRETES,
            "r.ics",
            ics_lembrete("rem-alias-1", titulo="Na lista com emoji"),
        )
        token = self.emitir(
            "alias",
            ("events:pessoal:read", "reminders:lembretes:read"),
        )
        cals = self.assert_ok(self.req("GET", "/v1/calendars", token=token))
        self.assertEqual(
            [i["name"] for i in cals["items"]],
            ["Minha Agenda", "Lembretes ⚠️"],
        )
        eventos = self.assert_ok(
            self.req(
                "GET",
                "/v1/events",
                token=token,
                params={"from": "2026-12-15", "to": "2026-12-15"},
            )
        )
        self.assertEqual(eventos["count"], 1)
        self.assertEqual(eventos["items"][0]["title"], "Na agenda renomeada")
        lembretes = self.assert_ok(
            self.req("GET", "/v1/reminders", token=token)
        )
        self.assertEqual(lembretes["count"], 1)
        self.assertEqual(lembretes["items"][0]["title"], "Na lista com emoji")


if __name__ == "__main__":
    unittest.main()
