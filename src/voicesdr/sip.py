"""Minimal SIP over WebSocket (RFC 7118) user agent: register an extension, answer the INVITE that a
click-to-call API sends to it, hang up. Media is WebRTC (aiortc). Enough to stand in for a PBX's browser
webphone, so a voice agent can use the company's existing phone numbers without a SIP trunk.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import ssl
import string
from dataclasses import dataclass, field

import websockets

log = logging.getLogger("voicesdr.sip")


def rnd(n: int = 10) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


@dataclass
class Msg:
    first: str
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: str = ""

    @classmethod
    def parse(cls, raw: str) -> Msg:
        head, _, body = raw.partition("\r\n\r\n")
        lines = head.split("\r\n")
        hs = []
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hs.append((k.strip(), v.strip()))
        return cls(lines[0], hs, body)

    def get(self, name: str) -> str | None:
        n = name.lower()
        return next((v for k, v in self.headers if k.lower() == n), None)

    def all(self, name: str) -> list[str]:
        n = name.lower()
        return [v for k, v in self.headers if k.lower() == n]

    @property
    def is_request(self) -> bool:
        return not self.first.startswith("SIP/2.0")

    @property
    def method(self) -> str:
        return self.first.split(" ")[0] if self.is_request else (self.get("CSeq") or " ").split(" ")[-1]

    @property
    def status(self) -> int:
        return 0 if self.is_request else int(self.first.split(" ")[1])

    def render(self) -> str:
        hs = [(k, v) for k, v in self.headers if k.lower() != "content-length"]
        hs.append(("Content-Length", str(len(self.body.encode()))))
        return self.first + "\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hs) + "\r\n" + self.body


def digest(user: str, pwd: str, method: str, uri: str, chal: str) -> str:
    p = {}
    for part in chal.replace("Digest ", "", 1).split(","):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            p[k] = v.strip('"')
    def md5(s):
        return hashlib.md5(s.encode()).hexdigest()
    ha1, ha2 = md5(f"{user}:{p['realm']}:{pwd}"), md5(f"{method}:{uri}")
    auth = f'Digest username="{user}", realm="{p["realm"]}", nonce="{p["nonce"]}", uri="{uri}", algorithm=MD5'
    if "auth" in p.get("qop", ""):
        nc, cn = "00000001", rnd(16)
        auth += f', qop=auth, nc={nc}, cnonce="{cn}", response="{md5(f"{ha1}:{p["nonce"]}:{nc}:{cn}:auth:{ha2}")}"'
    else:
        auth += f', response="{md5(f"{ha1}:{p["nonce"]}:{ha2}")}"'
    if "opaque" in p:
        auth += f', opaque="{p["opaque"]}"'
    return auth


class Extension:
    """A registered extension. on_invite(msg) -> answer SDP, or None to decline."""

    def __init__(self, domain: str, ramal: str, senha: str, on_invite, on_bye, port: int = 6443,
                 origin: str | None = None):
        self.domain, self.user, self.pwd, self.port = domain, ramal, senha, port
        self.on_invite, self.on_bye, self.origin = on_invite, on_bye, origin
        self.host = f"{rnd()}.invalid"
        self.contact = f"<sip:{ramal}@{self.host};transport=ws>"
        self.ws = None
        self.cseq = 0
        self.registered = asyncio.Event()
        self.dialog: dict | None = None
        self._reg_callid = rnd(16)
        self._reg_tag = rnd(8)
        self._expires = 300
        self._last_auth = None

    def _via(self) -> str:
        return f"SIP/2.0/WSS {self.host};branch=z9hG4bK{rnd(12)}"

    async def _send(self, m: Msg) -> None:
        log.debug(">> %s", m.first)
        await self.ws.send(m.render())

    async def unregister(self) -> None:
        """Expires 0: the extension is offline again until the next call."""
        self._expires = 0
        try:
            await self._register(self._last_auth)
            await asyncio.sleep(0.5)
        except Exception:  # noqa: BLE001 - the socket may already be gone
            pass

    async def _register(self, auth: str | None = None) -> None:
        self.cseq += 1
        uri = f"sip:{self.domain}"
        hs = [("Via", self._via()), ("Max-Forwards", "70"), ("To", f"<sip:{self.user}@{self.domain}>"),
              ("From", f"<sip:{self.user}@{self.domain}>;tag={self._reg_tag}"), ("Call-ID", self._reg_callid),
              ("CSeq", f"{self.cseq} REGISTER"), ("Contact", f"{self.contact};expires={self._expires}"),
              ("Expires", str(self._expires)),
              ("User-Agent", "voice-sdr-agent/0.1"), ("Allow", "INVITE,ACK,CANCEL,BYE,OPTIONS")]
        if not auth and self._expires == 0 and getattr(self, "_chal", None):
            auth = digest(self.user, self.pwd, "REGISTER", f"sip:{self.domain}", self._chal)
        if auth:
            hs.append(("Authorization", auth))
        await self._send(Msg(f"REGISTER {uri} SIP/2.0", hs))

    def _reply(self, req: Msg, code: int, reason: str, extra=(), body: str = "", to_tag: str | None = None) -> Msg:
        to = req.get("To") or ""
        if to_tag and ";tag=" not in to:
            to += f";tag={to_tag}"
        hs = [("Via", v) for v in req.all("Via")] + [("Record-Route", r) for r in req.all("Record-Route")]
        hs += [("From", req.get("From")), ("To", to), ("Call-ID", req.get("Call-ID")), ("CSeq", req.get("CSeq"))]
        hs += list(extra)
        return Msg(f"SIP/2.0 {code} {reason}", hs, body)

    async def run(self) -> None:
        ctx = ssl.create_default_context()
        async with websockets.connect(f"wss://{self.domain}:{self.port}", subprotocols=["sip"], ssl=ctx,
                                      compression=None, origin=self.origin,
                                      ping_interval=20) as ws:
            self.ws = ws
            await self._register()
            reg_task = asyncio.create_task(self._refresh())
            try:
                async for raw in ws:
                    await self._handle(Msg.parse(raw if isinstance(raw, str) else raw.decode()))
            finally:
                reg_task.cancel()

    async def _refresh(self) -> None:
        while True:
            await asyncio.sleep(240)
            await self._register()

    async def _handle(self, m: Msg) -> None:
        log.debug("<< %s", m.first)
        if not m.is_request:
            if m.method == "REGISTER":
                if m.status in (401, 407):
                    chal = m.get("WWW-Authenticate") or m.get("Proxy-Authenticate")
                    self._chal = chal
                    await self._register(digest(self.user, self.pwd, "REGISTER", f"sip:{self.domain}", chal))
                elif m.status == 200:
                    self.registered.set()
                    log.info("ramal %s registrado", self.user)
                else:
                    log.error("REGISTER falhou: %s", m.first)
            return
        meth = m.method
        if meth == "OPTIONS":
            await self._send(self._reply(m, 200, "OK"))
        elif meth == "INVITE":
            if self.dialog and self.dialog["callid"] != m.get("Call-ID"):
                await self._send(self._reply(m, 486, "Busy Here"))
                return
            tag = rnd(8)
            await self._send(self._reply(m, 100, "Trying"))
            sdp = await self.on_invite(m)
            if not sdp:
                await self._send(self._reply(m, 603, "Decline", to_tag=tag))
                return
            self.dialog = {"callid": m.get("Call-ID"), "local": (m.get("To") or "") + f";tag={tag}",
                           "remote": m.get("From"), "target": (m.get("Contact") or "").strip("<>").split(">")[0],
                           "route": m.all("Record-Route"), "cseq": 1}
            await self._send(self._reply(m, 200, "OK", extra=[("Contact", self.contact),
                                                              ("Content-Type", "application/sdp")], body=sdp, to_tag=tag))
        elif meth in ("BYE", "CANCEL"):
            await self._send(self._reply(m, 200, "OK"))
            if self.dialog and self.dialog["callid"] == m.get("Call-ID"):
                self.dialog = None
                await self.on_bye()
        elif meth == "ACK":
            pass
        else:
            await self._send(self._reply(m, 200, "OK"))

    async def hangup(self) -> None:
        d = self.dialog
        if not d:
            return
        self.dialog = None
        d["cseq"] += 1
        target = d["target"].split(";")[0] if d["target"] else f"sip:{self.domain}"
        hs = [("Via", self._via()), ("Max-Forwards", "70")] + [("Route", r) for r in d["route"]]
        hs += [("From", d["local"]), ("To", d["remote"]), ("Call-ID", d["callid"]), ("CSeq", f"{d['cseq']} BYE")]
        await self._send(Msg(f"BYE {d['target'] or target} SIP/2.0", hs))
