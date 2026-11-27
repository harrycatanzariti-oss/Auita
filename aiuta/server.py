"""The small local web server behind Aiuta's window and the family setup page.

- "/"       the window they use: the big Talk button and the picture tiles
- "/setup"  the family setup page: people, shortcuts, language
- "/help/"  the page a helper opens to see the screen (also published online, see aiuta/calls.py)

Listening and talking happen in the window, using the speech recognition and
voices built into Microsoft Edge, so Aiuta needs no speech software of its
own. The words are sent here, and this decides what to open.

It is only reachable on this computer (127.0.0.1), never from the internet or
the home Wi-Fi, and every request must carry a secret key that only Aiuta's
own window knows, so a website can't change the settings behind their back.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import actions, button, calls, config, i18n, window
from .brain import Brain

WEB_DIR = Path(__file__).resolve().parent / "web"
MASK = "••••••••"
DEFAULT_PORT = 47610
MAX_TILES = 8
# Files anyone may load: the helper's page and what it needs. No settings, nothing private.
PUBLIC = {
    "/icon.png": ("icon.png", "image/png"),
    "/aiuta.css": ("aiuta.css", "text/css; charset=utf-8"),
    "/geist.woff2": ("geist.woff2", "font/woff2"),
    "/peerjs.min.js": ("peerjs.min.js", "text/javascript; charset=utf-8"),
    "/help/": ("help/index.html", "text/html; charset=utf-8"),
    "/help/index.html": ("help/index.html", "text/html; charset=utf-8"),
}


class AiutaServer:
    def __init__(self, port: int = DEFAULT_PORT, cfg_path=None, runner=None, key: str | None = None,
                 desktop=None, make_provider=None, ring=None, notify=None, open_window=None,
                 hardware_button: bool = False):
        self.cfg_path = cfg_path
        self.key = key or secrets.token_urlsafe(24)
        self.runner = runner or actions.Runner()
        self.desktop = desktop            # tests pass a pretend screen
        self.make_provider = make_provider  # tests pass a pretend AI
        self.ring = ring or calls.ring       # tests pass a pretend phone
        self.notify = notify or calls.publish
        self.compact = window.compact
        self.open_window = open_window      # the launcher's, so the button can open the window
        self.router: calls.Router | None = None
        self.page_seen = 0.0                # when the window last finished loading
        self.lock = threading.Lock()
        self.brain = Brain(config.load(cfg_path), runner=self.runner)
        self._load_agent()
        self.button = button.Button(self.button_pressed) if hardware_button else None
        self._set_button()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.port = self.httpd.server_address[1]

    # ---- state -------------------------------------------------------------

    def _load_agent(self) -> None:
        from . import agent

        self.brain.agent = None
        cfg = self.brain.cfg
        if cfg["plan"] == "free" and self.make_provider is None:
            return
        try:
            self.brain.agent = agent.build(cfg, self.brain, self.desktop, self.make_provider)
        except Exception as e:  # missing package or key: keep working on the free plan
            print("AI agent is off:", e)

    def reload(self, cfg: dict) -> None:
        with self.lock:
            old = self.brain.agent
            if old is not None:
                old.stop()
            self.brain = Brain(cfg, runner=self.runner)
            self._load_agent()
        self._set_button()

    def _set_button(self) -> None:
        if self.button is not None:
            self.button.set_key(self.brain.cfg["help"]["button"])

    def agent_status(self) -> dict:
        a = self.brain.agent
        if a is None:
            return {"working": False, "steps": [], "question": "", "reply": "", "ran": ""}
        return a.status()

    def url(self, page: str = "") -> str:
        return f"http://127.0.0.1:{self.port}/{page}?key={self.key}"

    def ui_info(self) -> dict:
        cfg = self.brain.cfg
        loc = i18n.get(cfg["language"])
        tiles = [{"kind": "shortcut", "name": s["name"], "label": s["name"], "action": s["action"]}
                 for s in cfg["shortcuts"]]
        tiles += [{"kind": "contact", "name": c["name"], "action": "call",
                   "label": loc.data["ui"]["call_tile"].format(name=c["name"])}
                  for c in cfg["contacts"] if (c["phone"] or c["call_link"]) and not c["helper"]]
        helpers = [{"name": c["name"], "initials": calls.initials(c["name"])}
                   for c in config.helpers(cfg)]
        return {
            "lang": loc.lang,
            "speech": loc.data["speech"],
            "person_name": cfg["person_name"],
            "helper_name": cfg["helper_name"],
            "speak_replies": cfg["speak_replies"],
            "set_up": bool(cfg["shortcuts"] or cfg["contacts"]),
            "helpers": helpers,
            "poke_key": button.poke_key(cfg["help"]["button"]),
            "plan": cfg["plan"] if self.brain.agent is not None else "free",
            "tiles": tiles[:MAX_TILES],
            "ui": loc.data["ui"],
        }

    # ---- call for help -----------------------------------------------------

    def turns(self) -> calls.Turns:
        base = Path(self.cfg_path).parent if self.cfg_path else config.config_dir()
        return calls.Turns(base / "turns.json")

    def help_call(self, body: dict) -> tuple[int, dict]:
        """Start ringing: the family (by the chosen route), or one person by name.

        The window has already started sharing the screen and is waiting for an answer.
        """
        cfg = self.brain.cfg
        words = i18n.get(cfg["language"]).data["text"]
        call_id, call_key = str(body.get("call", "")), str(body.get("key", ""))
        if not (calls.CODE.fullmatch(call_id) and calls.CODE.fullmatch(call_key)):
            return 400, {"error": "bad call code"}
        helpers, route = config.helpers(cfg), cfg["help"]["route"]
        name = str(body.get("name", ""))
        if name:
            helpers = [c for c in helpers if c["name"].lower() == name.lower()]
            route = "in_order"
        if not helpers:
            return 400, {"error": "not a helper", "reply": self.brain.t("no_helpers")}
        with self.lock:
            if self.router is not None:
                self.router.stop()
            self.router = calls.Router(cfg, call_id, call_key, words, helpers, route,
                                       cfg["help"]["ring_seconds"], ring=self.ring,
                                       notify=self.notify, turns=self.turns())
            self.router.start()
        self.compact(True)
        return 200, {"ok": True, "route": route, "helpers": [h["name"] for h in helpers]}

    def help_status(self) -> dict:
        r = self.router
        if r is None:
            return {"ringing": [], "rung": [], "answered": "", "result": "", "route": ""}
        st = r.status()
        if st["result"] == "failed":
            st["reply"] = self.brain.t("ring_failed_all")
        return st

    def button_pressed(self) -> None:
        """The physical button: open the window if needed, then press the call key into it."""
        r = self.router
        if r is not None and not r.result:
            return  # already calling
        if not window.exists() and self.open_window is not None:
            opened = time.monotonic()
            self.open_window(self.url())
            deadline = opened + 20
            while self.page_seen < opened and time.monotonic() < deadline:
                time.sleep(0.2)
            time.sleep(0.5)
        window.press_into_window(button.poke_key(self.brain.cfg["help"]["button"]))

    def help_invite(self, body: dict) -> tuple[int, dict]:
        """Setup: send a helper their link, or ring them once to check it works."""
        cfg = self.brain.cfg  # saved settings only: the ringing code must already be stored
        loc = i18n.get(cfg["language"])
        name = str(body.get("name", ""))
        person = next((c for c in config.helpers(cfg) if c["name"].lower() == name.lower()), None)
        if person is None:
            return 400, {"error": loc.data["setup"]["save_first"]}
        link = calls.join_link(cfg, person)
        how = body.get("how")
        text = loc.t("invite_text", person=cfg["person_name"], link=link)
        if how == "test":
            try:
                self.ring(cfg, person, link, loc.data["text"], test=True)
            except calls.RingError:
                return 502, {"error": loc.t("ring_failed", contact=person["name"],
                                            helper=cfg["helper_name"])}
            return 200, {"reply": loc.data["setup"]["test_rang"].format(name=person["name"])}
        if how in ("email", "whatsapp"):
            brain = Brain(cfg, runner=self.runner)
            subject = loc.t("invite_subject", person=cfg["person_name"])
            intent = {"intent": "email" if how == "email" else "message",
                      "contact": person["name"], "subject": subject, "text": text}
            return 200, brain.act(intent).to_dict()
        return 200, {"link": link, "text": text}

    # ---- running -----------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def stop(self) -> None:
        if self.button is not None:
            self.button.stop()
        if self.router is not None:
            self.router.stop()
        self.httpd.shutdown()
        self.httpd.server_close()

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False).encode())

            def _page_key_ok(self) -> bool:
                q = parse_qs(urlparse(self.path).query)
                given = (q.get("key") or [""])[0]
                return secrets.compare_digest(given, server.key)

            def _header_key_ok(self) -> bool:
                # A custom header can't be added by another website's form or link.
                return secrets.compare_digest(self.headers.get("X-Aiuta-Key", ""), server.key)

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/ping":
                    return self._json(200, {"app": "aiuta"})
                if path == "/help":
                    self.send_response(301)
                    self.send_header("Location", "/help/")
                    self.end_headers()
                    return
                if path in PUBLIC:
                    name, ctype = PUBLIC[path]
                    return self._send(200, (WEB_DIR / name).read_bytes(), ctype)
                if path.startswith("/locales/") and path[9:-5] in i18n.available() \
                        and path.endswith(".json"):
                    return self._send(200, (i18n.LOCALE_DIR / path[9:]).read_bytes(),
                                      "application/json; charset=utf-8")
                if path in ("/", "/setup"):
                    if not self._page_key_ok():
                        return self._send(403, b"Please open Aiuta from its desktop icon.",
                                          "text/plain; charset=utf-8")
                    page = "index.html" if path == "/" else "setup.html"
                    return self._send(200, (WEB_DIR / page).read_bytes(), "text/html; charset=utf-8")
                if not self._header_key_ok():
                    return self._json(403, {"error": "not allowed"})
                if path == "/api/ui":
                    return self._json(200, server.ui_info())
                if path == "/api/status":
                    return self._json(200, server.agent_status())
                if path == "/api/help/status":
                    return self._json(200, server.help_status())
                if path == "/api/config":
                    cfg = config.load(server.cfg_path)
                    for section, field in config.SECRET_FIELDS:
                        if cfg[section].get(field):
                            cfg[section][field] = MASK
                    loc = i18n.get(cfg["language"])
                    return self._json(200, {"config": cfg, "languages": i18n.available(),
                                            "setup": loc.data["setup"]})
                self._json(404, {})

            def do_POST(self):
                path = urlparse(self.path).path
                if not self._header_key_ok():
                    return self._json(403, {"error": "not allowed"})
                try:
                    length = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
                    body = json.loads(self.rfile.read(length) or b"{}")
                except (ValueError, json.JSONDecodeError):
                    return self._json(400, {"error": "That wasn't valid."})

                if path == "/api/hear":
                    with server.lock:
                        result = server.brain.hear(str(body.get("text", ""))[:500])
                    return self._json(200, result.to_dict())

                if path == "/api/stop":
                    agent = server.brain.agent
                    if agent is not None:
                        agent.stop()
                    return self._json(200, {"ok": True})

                if path == "/api/answer":
                    agent = server.brain.agent
                    if agent is not None and agent.waiting:
                        agent.answer(bool(body.get("yes")))
                    return self._json(200, {"ok": True})

                if path == "/api/tile":
                    with server.lock:
                        brain = server.brain
                        brain.pending = None
                        if body.get("kind") == "contact":
                            result = brain.act({"intent": "call", "contact": body.get("name", "")})
                        else:
                            result = brain.run_shortcut(body.get("name", ""))
                    return self._json(200, result.to_dict())

                if path == "/api/config":
                    old = config.load(server.cfg_path)
                    for section, field in config.SECRET_FIELDS:
                        if (body.get(section) or {}).get(field) == MASK:
                            body[section][field] = old[section].get(field, "")
                    try:
                        cfg = config.save(body, server.cfg_path)
                    except config.ConfigError as e:
                        return self._json(400, {"error": str(e)})
                    server.reload(cfg)
                    return self._json(200, {"ok": True})

                if path == "/api/help/call":
                    return self._json(*server.help_call(body))

                if path == "/api/help/answered":
                    if server.router is not None:
                        server.router.answered_by(str(body.get("who", "")))
                    return self._json(200, {"ok": True})

                if path == "/api/help/stop":
                    if server.router is not None:
                        server.router.stop()
                    server.compact(False)
                    return self._json(200, {"ok": True})

                if path == "/api/hello":
                    server.page_seen = time.monotonic()
                    return self._json(200, {"ok": True})

                if path == "/api/help/invite":
                    return self._json(*server.help_invite(body))

                if path == "/api/help/window":
                    server.compact(bool(body.get("compact")))
                    return self._json(200, {"ok": True})

                if path == "/api/test":
                    try:
                        if body.get("kind") == "contact":
                            cfg = config.validate({**server.brain.cfg, "contacts": [body["item"]]})
                            brain = Brain(cfg, runner=server.runner)
                            how = "email" if body.get("how") == "email" else "call"
                            result = brain.act({"intent": how, "contact": cfg["contacts"][0]["name"]})
                        else:
                            cfg = config.validate({**server.brain.cfg, "shortcuts": [body["item"]]})
                            result = Brain(cfg, runner=server.runner).run_shortcut(
                                cfg["shortcuts"][0]["name"])
                    except (config.ConfigError, KeyError, IndexError, TypeError) as e:
                        return self._json(400, {"error": str(e) or "That wasn't valid."})
                    return self._json(200, result.to_dict())

                self._json(404, {})

        return Handler
