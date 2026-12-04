"""Client tools the voice agent calls mid-call. Answered by this code, over the same WebSocket as the audio,
so no public endpoint is needed. Guards: no slot outside the list, booking happens once, an API failure never
drops the call."""

from __future__ import annotations

from typing import Protocol

from .rules import qualify


class Calendar(Protocol):
    def free_slots(self) -> list[dict]: ...  # [{"label": "quarta, 09/12, às 9h30", "start": iso}]
    def book(self, start: str, **details) -> dict: ...  # {"ok": bool, ...}


class Crm(Protocol):
    def meeting(self, lead_id: str, start: str, summary: str) -> None: ...
    def opt_out(self, lead_id: str) -> None: ...


class Tools:
    def __init__(self, conversation_id: str, lead: dict, calendar: Calendar, crm: Crm | None = None):
        self.conversation_id, self.lead, self.calendar, self.crm = conversation_id, lead, calendar, crm
        self.state: dict = {"events": []}

    def __call__(self, name: str, args: dict) -> dict:
        try:
            res = self._call(name, args)
        except Exception as e:  # noqa: BLE001 - the call must survive an API failure
            res = {"erro": f"falha interna ({type(e).__name__}). Diga que um consultor retorna para combinar."}
        self.state["events"].append({"tool": name, "args": args, "result": res})
        return res

    def _call(self, name: str, a: dict) -> dict:
        if name == "qualificar_lead":
            d = qualify(city=a.get("cidade"), monthly_bill=a.get("conta_luz_mensal"), owns_property=a.get("imovel_proprio"),
                        decision_maker=a.get("quem_decide"), roof=a.get("telhado"))
            self.state.update(answers=a, decision=d.decision, notes=d.notes)
            return d.for_agent()
        if name == "horarios_disponiveis":
            if self.state.get("decision") not in ("book", "book_with_decider"):
                return {"erro": "Só depois de qualificar_lead decidir agendar."}
            if self.state.get("booked"):
                return {"erro": "A visita já está marcada. Despeça-se e desligue."}
            slots = self.calendar.free_slots()
            self.state["slots"] = {s["label"]: s["start"] for s in slots}
            if not slots:
                self.state["no_slot"] = True
                return {"horarios": [], "orientacao": "Sem horário. Diga que um consultor retorna hoje para combinar."}
            return {"horarios": [s["label"] for s in slots[:4]]}
        if name == "marcar_visita":
            if self.state.get("booked"):
                return {"ok": True, "ja_marcada": self.state["booked"], "orientacao": "Já estava marcada. Despeça-se."}
            label = a.get("horario", "")
            start = self.state.get("slots", {}).get(label)
            if not start:
                return {"erro": "Horário fora da lista. Ofereça um dos horários de horarios_disponiveis."}
            summary = "; ".join(f"{k}: {v}" for k, v in self.state.get("answers", {}).items())
            ev = self.calendar.book(start, name=self.lead.get("name", ""), phone=self.lead.get("phone", ""),
                                    email=a.get("email", ""), summary=summary)
            if not ev.get("ok"):
                return {"erro": "Não consegui marcar agora. Diga que um consultor confirma o horário hoje."}
            self.state.update(booked=label, start=start)
            if self.crm and self.lead.get("id"):
                self.crm.meeting(self.lead["id"], start, summary)
            return {"ok": True, "confirmar": f"Visita técnica {label}.", "orientacao": "Confirme uma vez, despeça-se e desligue."}
        if name == "nao_ligar_mais":
            self.state["opt_out"] = True
            if self.crm and self.lead.get("id"):
                self.crm.opt_out(self.lead["id"])
            return {"ok": True, "orientacao": "Peça desculpas, confirme que não vamos mais ligar e desligue."}
        return {"erro": f"ferramenta desconhecida: {name}"}

    def outcome(self) -> str:
        s = self.state
        if s.get("opt_out"):
            return "asked not to be called"
        if s.get("booked"):
            return f"visit booked: {s['booked']}"
        if s.get("no_slot"):
            return "qualified, no free slot: consultant calls back"
        if s.get("decision") == "not_now":
            return "not qualified now"
        if s.get("decision"):
            return f"qualified ({s['decision']}), not booked"
        return "no qualification"


class FakeCalendar:
    """Demo calendar: two weekday slots, books nothing real."""

    def __init__(self, slots: list[dict] | None = None):
        self.slots = slots if slots is not None else [
            {"label": "segunda, 07/12, às 10h", "start": "2026-12-07T10:00:00-03:00"},
            {"label": "terça, 08/12, às 15h", "start": "2026-12-08T15:00:00-03:00"}]
        self.booked: list[tuple[str, dict]] = []

    def free_slots(self) -> list[dict]:
        return self.slots

    def book(self, start: str, **details) -> dict:
        self.booked.append((start, details))
        return {"ok": True}
