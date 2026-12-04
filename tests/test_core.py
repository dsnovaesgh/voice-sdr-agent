import asyncio

import pytest

from voicesdr.call import Call, Speaker
from voicesdr.rules import qualify
from voicesdr.sip import Msg, digest
from voicesdr.tools import FakeCalendar, Tools

GOOD = dict(cidade="Goiânia", conta_luz_mensal=600, imovel_proprio=True, telhado="laje", quem_decide="eu decido")


def tools(cal=None, crm=None):
    return Tools("c1", {"id": "L1", "name": "João", "phone": "+5562"}, cal or FakeCalendar(), crm)


# rules
def test_good_lead_books():
    assert qualify(city="goiania", monthly_bill=600, owns_property=True, decision_maker="dono", roof="telha").decision == "book"


@pytest.mark.parametrize("kw", [dict(city="Brasília"), dict(monthly_bill=120), dict(owns_property=False)])
def test_not_now(kw):
    base = dict(city="Goiânia", monthly_bill=600, owns_property=True, decision_maker="dono", roof="laje")
    assert qualify(**{**base, **kw}).decision == "not_now"


def test_not_decider_asks_for_decider():
    d = qualify(city="Goiânia", monthly_bill=600, owns_property=True, decision_maker="minha mãe", roof="laje")
    assert d.decision == "book_with_decider" and "decision maker not confirmed" in d.notes


def test_spoken_reasons_never_quote_price():
    for kw in ({}, {"city": "Recife"}, {"monthly_bill": 50}, {"owns_property": False}):
        base = dict(city="Goiânia", monthly_bill=600, owns_property=True, decision_maker="dono")
        assert "R$" not in qualify(**{**base, **kw}).say


# tools
class Crm:
    def __init__(self):
        self.calls = []

    def meeting(self, *a):
        self.calls.append("meeting")

    def opt_out(self, *a):
        self.calls.append("opt_out")


def test_books_once_and_only_listed_slots():
    t, crm = tools(crm=Crm()), None
    crm = t.crm
    assert "erro" in t("horarios_disponiveis", {})  # not qualified yet
    t("qualificar_lead", GOOD)
    slots = t("horarios_disponiveis", {})["horarios"]
    assert "erro" in t("marcar_visita", {"horario": "sábado às 18h"})
    assert t("marcar_visita", {"horario": slots[0]})["ok"]
    assert t("marcar_visita", {"horario": slots[1]})["ja_marcada"] == slots[0]
    assert len(t.calendar.booked) == 1 and crm.calls == ["meeting"]


def test_calendar_failure_does_not_drop_the_call():
    class Broken(FakeCalendar):
        def free_slots(self):
            raise TimeoutError

    t = tools(Broken())
    t("qualificar_lead", GOOD)
    assert "erro" in t("horarios_disponiveis", {}) and t.outcome().startswith("qualified")


def test_opt_out_reaches_crm():
    t = tools(crm=Crm())
    assert t("nao_ligar_mais", {})["ok"] and t.crm.calls == ["opt_out"] and t.outcome() == "asked not to be called"


# sip
def test_parse_and_render_roundtrip():
    raw = "SIP/2.0 401 Unauthorized\r\nVia: a\r\nVia: b\r\nCSeq: 1 REGISTER\r\nContent-Length: 0\r\n\r\n"
    m = Msg.parse(raw)
    assert m.status == 401 and m.method == "REGISTER" and m.all("via") == ["a", "b"]
    assert Msg.parse(m.render()).render() == m.render()


def test_digest_matches_rfc2617_example():
    chal = ('Digest realm="testrealm@host.com", qop="auth", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", '
            'opaque="5ccc069c403ebaf9f0171e9517f40e41"')
    out = digest("Mufasa", "Circle Of Life", "GET", "/dir/index.html", chal)
    assert 'username="Mufasa"' in out and "qop=auth" in out and 'opaque="5ccc069c403ebaf9f0171e9517f40e41"' in out


# media
def test_speaker_pads_with_silence_and_flushes():
    s = Speaker()
    s.play(b"\x01\x00" * 100)
    first = s.next_chunk()
    assert len(first) == 640 and first[:200] == b"\x01\x00" * 100 and first[200:] == b"\0" * 440
    s.play(b"\x02\x00" * 1000)
    s.flush()
    assert s.next_chunk() == b"\0" * 640


async def test_declines_invite_it_did_not_ask_for():
    c = Call("+5562", {"name": "x"})
    assert await c.on_invite(Msg("INVITE sip:x SIP/2.0", [], "v=0")) is None
    await asyncio.sleep(0)
