# voice-sdr-agent

An outbound voice SDR on a real phone line. It calls a lead who asked to be contacted, qualifies them in Portuguese and books a visit, while **the decisions are made by code**, not by the model.

The demo company is fictional (Sol Forte Energia, a solar installer). I run a version of this for my own business; this repository has no customer data.

## What happens on a call

```mermaid
sequenceDiagram
    participant S as This service
    participant P as PBX (API4Com)
    participant L as Lead's phone
    participant A as ElevenLabs Agent
    S->>P: REGISTER extension (SIP over WebSocket)
    S->>P: POST /dialer (click-to-call)
    P->>S: INVITE (WebRTC offer)
    S->>P: 200 OK (answer)
    P->>L: calls the lead, bridges audio
    S->>A: call audio, PCM 16 kHz, streamed
    A->>S: agent audio, played into the call
    A->>S: tool call: qualificar_lead
    S->>A: decision from rules.py
    A->>S: tool call: marcar_visita
    S->>A: booked (calendar)
    S->>P: BYE, then REGISTER expires=0
```

- **No SIP trunk, no public endpoint.** The service plays the part of the PBX's browser webphone: it registers the extension over SIP/WebSocket and answers with WebRTC ([aiortc](https://github.com/aiortc/aiortc)). The click-to-call API rings it first, then dials the lead. Both connections go out from the server, so it runs on a box with no inbound ports.
- **The model talks, the code decides.** The agent (ElevenLabs Agents: speech-to-text, LLM, text-to-speech, interruptions) collects answers and calls tools. The tools are answered by this code over the same WebSocket as the audio: `rules.py` decides who qualifies, `tools.py` only books a slot that came from the calendar, and only once.
- **Guards in code:** the service answers only an INVITE it asked for (60 s window after the dial request) and keeps the extension registered only for the call. A calendar failure becomes "a consultant calls you back", never a dropped call. "Don't call me again" goes to the CRM as an opt-out.

## Result so far

One real call end to end, from the server to my own phone: the agent waited for "alô", asked the questions one at a time, the rules returned "book", it refused a time that was not in the calendar and booked one that was. About 3 minutes.

## Limits (honest)

- **Prototype, not in production with customers.** Tested with one PBX (API4Com, Kazoo-based). Another PBX needs its own `dial()` and maybe a different WebSocket `Origin`.
- **It still sounds like a bot:** turn-taking is quick and it once spoke on line noise before the person said anything. The next work is waiting for real speech and a better Portuguese voice.
- **Outbound only to people who asked.** Calling cold lists is telemarketing: in Brazil that means the 0303 prefix (Anatel) and a legal basis under the LGPD. This code does not handle that.
- The agent prompt and voice live on ElevenLabs (`agent.json` creates it); latency and cost depend on that platform.

## Run it

```bash
pip install -e ".[dev]"
pytest -q                               # rules, tools, SIP parsing/digest, audio pacing; no network
cp .env.example .env                    # fill in, then export the variables
python create_agent.py                  # creates the agent from agent.json, prints its id
python -m voicesdr.text_chat "Alô" "Pode falar" "Uns 600 reais"     # same agent and tools, by text
python -m voicesdr.call +5562999999999 "João"                       # a real call
```

## Layout

| File | What it does |
| --- | --- |
| `src/voicesdr/sip.py` | SIP over WebSocket: REGISTER with digest auth, answer INVITE, BYE, unregister |
| `src/voicesdr/call.py` | WebRTC media, audio bridge to the agent, click-to-call, call record |
| `src/voicesdr/tools.py` | The tools the agent calls, with guards; fake calendar for demos |
| `src/voicesdr/rules.py` | Who qualifies (region, bill, ownership, decision maker) |
| `src/voicesdr/text_chat.py` | Talk to the agent by text with the real tools |
| `agent.json` | Agent prompt, tools and audio formats |

## Related

- [lead-qualifier-agent](https://github.com/dsnovaesgh/lead-qualifier-agent): the same qualification on WhatsApp, with evals
- [agent-ops-kit](https://github.com/dsnovaesgh/agent-ops-kit): guard hooks and run records on the Claude Agent SDK
- [chatwoot-agent-bot](https://github.com/dsnovaesgh/chatwoot-agent-bot): AI agent tested end to end against a real Chatwoot in CI

## License

MIT
