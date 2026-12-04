"""Create the agent on ElevenLabs from agent.json. Pick a Portuguese-capable voice in the dashboard afterwards.

    VOICESDR_ELEVENLABS_KEY=... python create_agent.py
"""

import json
import os
from urllib.request import Request, urlopen

with open("agent.json", "rb") as f:
    body = f.read()
r = Request("https://api.elevenlabs.io/v1/convai/agents/create", body,
            {"xi-api-key": os.environ["VOICESDR_ELEVENLABS_KEY"], "Content-Type": "application/json"})
print(json.load(urlopen(r, timeout=30))["agent_id"])
