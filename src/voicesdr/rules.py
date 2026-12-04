"""Who gets a site visit. The model collects the answers; this function decides. It never sees the call.

Fictional company: Sol Forte Energia, a solar installer in Goiás, Brazil. Same rules as lead-qualifier-agent.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

SERVICE_AREA = {"goiania", "aparecida de goiania", "anapolis", "trindade", "senador canedo", "goianira", "hidrolandia"}
MIN_BILL = 250  # R$/month: below this the payback is too long to be worth a visit
DECIDES = ("dono", "dona", "proprietari", "socio", "socia", "eu decido", "decido sozinh", "sou eu", "eu e minha esposa",
           "eu e meu marido")


def norm(s: str | None) -> str:
    return " ".join(unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().split())


@dataclass
class Decision:
    decision: str  # book | book_with_decider | not_now
    say: str  # what the agent tells the person, in Portuguese
    notes: list[str] = field(default_factory=list)  # internal, never spoken

    def for_agent(self) -> dict:
        return {"decisao": self.decision, "motivo_para_falar": self.say, "ressalvas_internas": self.notes}


def qualify(*, city: str | None, monthly_bill: float | None, owns_property: bool | None, decision_maker: str | None,
            roof: str | None = None) -> Decision:
    notes = []
    if norm(city) and norm(city) not in SERVICE_AREA:
        return Decision("not_now", "Hoje a Sol Forte atende Goiânia e região metropolitana. Vou registrar seu contato "
                                   "para quando chegarmos aí.")
    if monthly_bill is not None and monthly_bill < MIN_BILL:
        return Decision("not_now", "Com essa conta, o sistema demora muito para se pagar. Te mando um material sobre "
                                   "economia de energia e, se a conta subir, a gente conversa.")
    if owns_property is False:
        return Decision("not_now", "Como o imóvel não é seu, a instalação depende do proprietário. Se ele topar, me chama "
                                   "que a gente marca.")
    if not norm(city):
        notes.append("city not confirmed")
    if monthly_bill is None:
        notes.append("bill not given")
    if "laje" not in norm(roof) and "telha" not in norm(roof):
        notes.append("roof type unknown: technician checks on site")
    if not any(t in norm(decision_maker) for t in DECIDES):
        return Decision("book_with_decider", "Faz sentido a visita, e quem decide precisa estar junto. Consegue?",
                        notes + ["decision maker not confirmed"])
    return Decision("book", "Faz sentido uma visita técnica gratuita para medir e simular a economia.", notes)
