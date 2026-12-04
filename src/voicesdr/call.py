"""One outbound call: SIP extension (WebSocket) + click-to-call API + WebRTC audio <-> ElevenLabs Agents.

1. Register the PBX extension over SIP/WebSocket (the job the browser webphone normally does).
2. Ask the PBX's click-to-call API to dial: it rings our extension first, we answer, then it calls the lead.
3. Stream call audio (PCM 16 kHz) to the agent's conversation WebSocket and play its audio back.
   Tool calls arrive on the same socket and are answered by tools.py.

Safety: we only answer an INVITE we asked for (60 s window after the dial request) and the extension is
registered only for the duration of the call.

    VOICESDR_* env vars, see README.  python -m voicesdr.call +5562999999999 "Nome"
"""

from __future__ import annotations

import asyncio
import base64
import fractions
import json
import logging
import os
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

import av
import numpy as np
import websockets
from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription

from .sip import Extension
from .tools import FakeCalendar, Tools

log = logging.getLogger("voicesdr.call")
RATE, FRAME, MAX_SECONDS = 16000, 320, 300


def env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        raise SystemExit(f"missing env var {name} (see README)")
    return v


def signed_url(agent_id: str, api_key: str) -> str:
    r = Request(f"https://api.elevenlabs.io/v1/convai/conversation/get-signed-url?agent_id={agent_id}",
                headers={"xi-api-key": api_key})
    return json.load(urlopen(r, timeout=20))["signed_url"]


def dial(api_token: str, extension: str, number: str) -> dict:
    """API4Com click-to-call. Another PBX: replace this function."""
    body = json.dumps({"extension": extension, "phone": number, "metadata": {"gateway": "voice-sdr-agent"}}).encode()
    r = Request("https://api.api4com.com/api/v1/dialer", body, {"Content-Type": "application/json", "Authorization": api_token})
    return json.load(urlopen(r, timeout=20))


class Speaker(MediaStreamTrack):
    """Plays the agent's 16 kHz PCM into the call, paced in real time; silence when there is nothing."""

    kind = "audio"

    def __init__(self):
        super().__init__()
        self.buf, self.pts, self.t0 = bytearray(), 0, None

    def play(self, pcm: bytes) -> None:
        self.buf.extend(pcm)

    def flush(self) -> None:  # the person interrupted
        self.buf.clear()

    def next_chunk(self) -> bytes:
        n = FRAME * 2
        chunk = bytes(self.buf[:n]).ljust(n, b"\0")
        del self.buf[:n]
        return chunk

    async def recv(self):
        if self.t0 is None:
            self.t0 = time.monotonic()
        wait = self.t0 + self.pts / RATE - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        f = av.AudioFrame(format="s16", layout="mono", samples=FRAME)
        f.planes[0].update(self.next_chunk())
        f.sample_rate, f.pts, f.time_base = RATE, self.pts, fractions.Fraction(1, RATE)
        self.pts += FRAME
        return f


class Call:
    def __init__(self, number: str, lead: dict, calendar=None, crm=None):
        self.number, self.lead = number, lead
        self.calendar, self.crm = calendar or FakeCalendar(), crm
        self.pc = None
        self.mic = None
        self.speaker = Speaker()
        self.answered, self.done = asyncio.Event(), asyncio.Event()
        self.expecting: float | None = None
        self.tools: Tools | None = None
        self.transcript: list[dict] = []

    async def on_invite(self, m) -> str | None:
        if self.pc or self.expecting is None or time.monotonic() - self.expecting > 60:
            log.warning("unexpected INVITE: declined")
            return None
        self.pc = RTCPeerConnection()
        self.pc.addTrack(self.speaker)

        @self.pc.on("track")
        def _track(track):
            self.mic = track

        await self.pc.setRemoteDescription(RTCSessionDescription(m.body, "offer"))
        await self.pc.setLocalDescription(await self.pc.createAnswer())
        self.answered.set()
        return self.pc.localDescription.sdp

    async def on_bye(self) -> None:
        self.done.set()

    def _say(self, who: str, text: str) -> None:
        self.transcript.append({"who": who, "text": text, "t": round(time.time(), 1)})
        log.info("%s: %s", who, text)

    async def conversation(self) -> None:
        await self.answered.wait()
        while self.mic is None:
            await asyncio.sleep(0.05)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        url = signed_url(env("VOICESDR_AGENT_ID"), env("VOICESDR_ELEVENLABS_KEY"))
        async with websockets.connect(url, max_size=2**23) as ws:
            first = (self.lead.get("name") or "").split(" ")[0]
            await ws.send(json.dumps({"type": "conversation_initiation_client_data", "dynamic_variables": {"nome": first}}))

            async def upstream():
                acc = bytearray()
                while not self.done.is_set():
                    try:
                        frame = await asyncio.wait_for(self.mic.recv(), 5)
                    except Exception:  # noqa: BLE001 - track ended
                        break
                    for out in resampler.resample(frame):
                        acc.extend(out.to_ndarray().astype(np.int16).tobytes())
                    if len(acc) >= RATE // 10 * 2:  # send every 100 ms
                        await ws.send(json.dumps({"user_audio_chunk": base64.b64encode(bytes(acc)).decode()}))
                        acc.clear()

            up = asyncio.create_task(upstream())
            try:
                while not self.done.is_set():
                    try:
                        ev = json.loads(await asyncio.wait_for(ws.recv(), 1))
                    except TimeoutError:
                        continue
                    await self.handle(ws, ev)
            except websockets.ConnectionClosed:
                log.info("agent ended the conversation")
            finally:
                up.cancel()
        await asyncio.sleep(2 + len(self.speaker.buf) / (RATE * 2))  # let the last sentence finish
        self.done.set()

    async def handle(self, ws, ev: dict) -> None:
        t = ev.get("type")
        if t == "conversation_initiation_metadata":
            self.tools = Tools(ev["conversation_initiation_metadata_event"]["conversation_id"], self.lead, self.calendar,
                               self.crm)
        elif t == "audio":
            self.speaker.play(base64.b64decode(ev["audio_event"]["audio_base_64"]))
        elif t == "interruption":
            self.speaker.flush()
        elif t == "ping":
            await ws.send(json.dumps({"type": "pong", "event_id": ev["ping_event"]["event_id"]}))
        elif t == "user_transcript":
            self._say("lead", ev["user_transcription_event"]["user_transcript"])
        elif t == "agent_response":
            self._say("agent", ev["agent_response_event"]["agent_response"])
        elif t == "client_tool_call":
            c = ev["client_tool_call"]
            res = self.tools(c["tool_name"], c.get("parameters") or {})
            self._say("tool", f"{c['tool_name']} -> {json.dumps(res, ensure_ascii=False)}")
            await ws.send(json.dumps({"type": "client_tool_result", "tool_call_id": c["tool_call_id"],
                                      "result": json.dumps(res, ensure_ascii=False), "is_error": "erro" in res}))

    async def run(self) -> dict:
        ext = Extension(env("VOICESDR_SIP_DOMAIN"), env("VOICESDR_SIP_EXTENSION"), env("VOICESDR_SIP_PASSWORD"),
                        self.on_invite, self.on_bye, origin=os.environ.get("VOICESDR_SIP_ORIGIN"))
        sip = asyncio.create_task(ext.run())
        await asyncio.wait_for(ext.registered.wait(), 15)
        self.expecting = time.monotonic()
        log.info("dialing: %s", dial(env("VOICESDR_PBX_TOKEN"), ext.user, self.number))
        conv = asyncio.create_task(self.conversation())
        try:
            await asyncio.wait_for(self.done.wait(), MAX_SECONDS)
        except TimeoutError:
            log.warning("max call length reached")
        finally:
            await ext.hangup()
            await ext.unregister()
            conv.cancel()
            if self.pc:
                await self.pc.close()
            sip.cancel()
        result = {"number": self.number, "outcome": self.tools.outcome() if self.tools else "no conversation",
                  "transcript": self.transcript}
        out = Path(os.environ.get("VOICESDR_DATA", "calls"))
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("aioice").setLevel(logging.WARNING)
    asyncio.run(Call(sys.argv[1], {"name": sys.argv[2] if len(sys.argv) > 2 else "", "phone": sys.argv[1]}).run())


if __name__ == "__main__":
    main()
