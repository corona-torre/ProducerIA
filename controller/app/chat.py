"""Live chat from Social Stream Ninja (Twitch, TikTok, …) as context for Chayo.

SSN relays chat through its free API server when "Send chat messages to API server" is on;
we join the session on channel 4 and keep the recent messages in memory.
"""
import json
import logging
import re
import threading
import time
from collections import deque

import websocket  # websocket-client, already installed with obsws-python

log = logging.getLogger("chat")

# Kept: chat messages, donations, follows, subs, raids, gifts. Dropped: presence noise.
NOISE_EVENTS = re.compile(r"join|left|leave|like|viewer|view_count|enter|exit|typing", re.IGNORECASE)


class Chat:
    def __init__(self, session: str, data_dir, keep: int = 200):
        self.session = session
        self.messages: deque[dict] = deque(maxlen=keep)
        self.data_dir = data_dir
        self.connected = False
        if session:
            threading.Thread(target=self._run, daemon=True).start()
        else:
            log.info("Chat desactivado: falta SSN_SESSION en .env")

    def _run(self):
        url = f"wss://io.socialstream.ninja/join/{self.session}/4"
        while True:
            ws = websocket.WebSocketApp(url, on_message=self._on_message,
                                        on_open=lambda _: self._set(True),
                                        on_close=lambda *_: self._set(False))
            ws.run_forever(ping_interval=30, ping_timeout=10)
            time.sleep(5)  # reconnect

    def _set(self, ok: bool):
        if ok != self.connected:
            log.info("Chat (Social Stream) %s", "conectado" if ok else "desconectado")
        self.connected = ok

    def _on_message(self, _ws, raw: str):
        try:
            data = json.loads(raw)
        except ValueError:
            return
        event = str(data.get("event") or "")
        if event and NOISE_EVENTS.search(event):  # joins/leaves/likes/viewer counts: Morris' call
            return
        if not data.get("chatname") and not data.get("hasDonation") and not event:
            return
        msg = {
            "t": time.time(),
            "name": data.get("chatname", ""),
            "text": strip_html(data.get("chatmessage", "")),
            "platform": data.get("type", ""),
            "donation": data.get("hasDonation") or "",
            "event": data.get("event") or "",
        }
        self.messages.append(msg)
        with open(self.data_dir / "chat.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")

    def recent(self, minutes: float = 5, limit: int = 12) -> list[dict]:
        since = time.time() - minutes * 60
        return [m for m in self.messages if m["t"] >= since][-limit:]

    def as_text(self, minutes: float = 5, limit: int = 12) -> str:
        lines = []
        for m in self.recent(minutes, limit):
            extra = f" [DONÓ {m['donation']}]" if m["donation"] else ""
            extra += f" [{m['event']}]" if m["event"] else ""
            lines.append(f"- {m['name']} ({m['platform']}): {m['text'][:200]}{extra}")
        return "\n".join(lines)


def strip_html(text: str) -> str:
    """SSN sends chat as HTML (emotes as <img>); keep the plain text."""
    return re.sub(r"<[^>]+>", "", text or "").strip()
