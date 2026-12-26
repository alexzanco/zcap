"""A local stand-in for the parts of the Telegram Bot API that zcap uses.

Tests import it. Run as a script, it is a server a person drives with curl:

    python fake_telegram.py --port 8081
    curl -s localhost:8081/control/messages
    curl -s -X POST 'localhost:8081/control/say?text=zcap-abc123'
    curl -s -X POST 'localhost:8081/control/press?answer=approve'
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

TOKEN = "123456:FAKE-token_for-tests-only"
PERSON = 1000


class FakeTelegram:
    def __init__(self, port: int = 0) -> None:
        self.messages: list[dict] = []
        self.updates: list[dict] = []
        self.calls: list[str] = []
        self.payloads: list[dict] = []
        self.failing: set[str] = set()
        self.documents: list[str] = []
        self._next_update = 1
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _reply(self, status: int, body: object) -> None:
                encoded = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self) -> None:
                self._reply(200, fake.messages)

            def do_POST(self) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                if parts.path.startswith("/control/"):
                    query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                    if parts.path == "/control/say":
                        fake.say(query["text"])
                    else:
                        fake.press(query.get("answer", "approve"))
                    self._reply(200, {"ok": True})
                    return
                prefix = f"/bot{TOKEN}/"
                if not parts.path.startswith(prefix):
                    self._reply(401, {"ok": False})
                    return
                method = parts.path.removeprefix(prefix)
                if method == "sendDocument":
                    payload = {"document": body.decode()}
                else:
                    payload = json.loads(body or b"{}")
                status, answer = fake.handle(method, payload)
                self._reply(status, answer)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> FakeTelegram:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    def handle(self, method: str, payload: dict) -> tuple[int, dict]:
        with self._lock:
            self.calls.append(method)
            self.payloads.append(payload)
            if method in self.failing:
                return 500, {"ok": False}
            if method == "getMe":
                return 200, {"ok": True, "result": {"username": "fake_zcap_bot"}}
            if method == "sendMessage":
                message = {**payload, "message_id": len(self.messages) + 1}
                self.messages.append(message)
                return 200, {"ok": True, "result": message}
            if method == "sendDocument":
                self.documents.append(payload["document"])
                return 200, {"ok": True, "result": {"message_id": 5000}}
            if method == "getUpdates":
                offset = payload.get("offset")
                if offset is not None:
                    self.updates = [
                        item for item in self.updates if item["update_id"] >= offset
                    ]
                batch = self.updates[: payload.get("limit", 100)]
                return 200, {"ok": True, "result": batch}
            return 200, {"ok": True, "result": True}

    def _add(self, **update: object) -> dict:
        with self._lock:
            item = {"update_id": self._next_update, **update}
            self._next_update += 1
            self.updates.append(item)
            return item

    def press(
        self,
        answer: str = "approve",
        *,
        message: int = -1,
        sender: int = PERSON,
        chat: int = PERSON,
    ) -> dict:
        """Press a button under one sent message."""
        sent = self.messages[message]
        buttons = sent["reply_markup"]["inline_keyboard"][0]
        data = next(
            item["callback_data"]
            for item in buttons
            if item["callback_data"].startswith(f"{answer}:")
        )
        return self._add(
            callback_query={
                "id": f"callback-{self._next_update}",
                "from": {"id": sender},
                "message": {
                    "message_id": sent["message_id"],
                    "chat": {"id": chat, "type": "private"},
                },
                "data": data,
            }
        )

    def replay(self, update: dict) -> None:
        self._add(callback_query=update["callback_query"])

    def say(self, text: str, *, sender: int = PERSON) -> None:
        self._add(
            message={
                "message_id": 9000 + self._next_update,
                "from": {"id": sender, "first_name": "Sam", "username": "sam"},
                "chat": {"id": sender, "type": "private"},
                "text": text,
            }
        )


if __name__ == "__main__":
    options = argparse.ArgumentParser()
    options.add_argument("--port", type=int, default=8081)
    fake = FakeTelegram(options.parse_args().port)
    print(f"fake Telegram on {fake.url}\ntoken: {TOKEN}", flush=True)
    fake.server.serve_forever()
