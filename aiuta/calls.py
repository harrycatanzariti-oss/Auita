"""Call for help: a family member sees their screen and talks them through it.

Like Be My Eyes, but for the computer, and the volunteers are the family. A
family member puts a handful of people on the "help call list" in setup. When
they're stuck, they press the big **Call family** button (or a physical button
on the desk, or say "I'm stuck"), and:

  1. Aiuta's window starts sharing the screen and the microphone, and waits.
  2. The router rings the family's phones through the free ntfy app
     (https://ntfy.sh), in the way the family chose:
       - "rotate":   one at a time, starting with a different person each call
                     (round robin), so nobody gets every call
       - "in_order": one at a time, first on the list first
       - "together": everyone at once; the first to answer takes it
     Anyone who was rung can answer until someone does. The others then get
     a quiet "missed call" note, so they know it's been handled.
  3. They press Answer and the help page opens in their browser (phone or
     computer). They see the screen live and they can both talk.

The picture and sound go straight between the two browsers (WebRTC). Nothing
is recorded, and nobody can connect unless Aiuta rang them: every call has its
own random code, which stops working when the call ends.

This file builds the links, sends the rings and runs the router. The calling
itself lives in the window (aiuta/web/index.html) and the help page
(aiuta/web/help/).
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

from . import config

CODE = re.compile(r"[A-Za-z0-9_-]{16,64}")
ROUTES = ("rotate", "in_order", "together")
TOGETHER_SECONDS = 60     # "everyone at once" rings this long
ONE_PERSON_SECONDS = 75   # calling one person by name, or the only helper


class RingError(Exception):
    pass


# ---- links -------------------------------------------------------------------------

def call_link(cfg: dict, call_id: str, call_key: str, to: str = "") -> str:
    """The page a helper opens to see this call. `to` is who it was sent to."""
    params = {"call": call_id, "key": call_key, "from": cfg["person_name"]}
    if to:
        params["to"] = to
    return cfg["help"]["viewer_url"] + "#" + urlencode(params)


def join_link(cfg: dict, helper: dict) -> str:
    """Sent once to a helper: how to get the calls on their phone or computer."""
    params = {"ring": helper["ring"], "from": cfg["person_name"]}
    if cfg["help"]["ntfy_server"] != config.DEFAULT_NTFY_SERVER:
        params["server"] = cfg["help"]["ntfy_server"]
    return cfg["help"]["viewer_url"] + "#" + urlencode(params)


# ---- ringing -----------------------------------------------------------------------

def ring_message(cfg: dict, helper: dict, link: str, words: dict, test: bool = False) -> dict:
    """The notification, as ntfy's JSON publishing format (handles any language)."""
    person = cfg["person_name"]
    return {
        "topic": helper["ring"],
        "title": words["ring_title"].format(person=person),
        "message": words["ring_test" if test else "ring_body"].format(person=person,
                                                                       name=helper["name"]),
        "priority": 5,                      # "urgent": rings even when the phone is quiet-ish
        "tags": ["telephone_receiver"],
        "click": link,
        "actions": [{"action": "view", "label": words["ring_answer"], "url": link, "clear": True}],
    }


def missed_message(cfg: dict, helper: dict, words: dict, answered_by: str, why: str) -> dict:
    """A quiet note after a call they didn't take: who did, or that it's over."""
    person = cfg["person_name"]
    if answered_by:
        body = words["missed_taken"].format(person=person, name=answered_by)
    elif why == "stopped":
        body = words["missed_hung_up"].format(person=person)
    else:
        body = words["missed_nobody"].format(person=person)
    return {"topic": helper["ring"], "title": words["missed_title"].format(person=person),
            "message": body, "priority": 2, "tags": ["white_check_mark" if answered_by else "phone"]}


def publish(cfg: dict, msg: dict, post=None) -> None:
    """Send one notification. Raises RingError if it couldn't be sent."""
    body = json.dumps(msg, ensure_ascii=False).encode()
    req = urllib.request.Request(cfg["help"]["ntfy_server"], data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        if post is not None:
            post(req)
            return
        with urllib.request.urlopen(req, timeout=10) as r:
            if r.status >= 300:
                raise RingError(f"ntfy said {r.status}")
    except RingError:
        raise
    except Exception as e:  # no internet, ntfy down
        raise RingError(str(e)) from e


def ring(cfg: dict, helper: dict, link: str, words: dict, test: bool = False, post=None) -> None:
    """Ring the helper's phone. Raises RingError if it couldn't be sent."""
    publish(cfg, ring_message(cfg, helper, link, words, test), post)


def initials(name: str) -> str:
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:1].upper()
    return (parts[0][:1] + parts[-1][:1]).upper()


# ---- who to ring first ---------------------------------------------------------------

class Turns:
    """Remembers whose turn it is next, for "rotate" (round robin)."""

    def __init__(self, path: Path | None):
        self.path = path

    def next_name(self) -> str:
        if not self.path:
            return ""
        try:
            return str(json.loads(self.path.read_text(encoding="utf-8")).get("next", ""))
        except Exception:
            return ""

    def set_next(self, name: str) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"next": name}), encoding="utf-8")
        except OSError:
            pass


def order(helpers: list[dict], route: str, first: str = "") -> list[dict]:
    """The order to ring them in. For "rotate", start with `first` if they're on the list."""
    names = [h["name"] for h in helpers]
    if route == "rotate" and first in names:
        i = names.index(first)
        return helpers[i:] + helpers[:i]
    return list(helpers)


def after(helpers: list[dict], name: str) -> str:
    """The person after `name` on the list (wrapping round)."""
    names = [h["name"] for h in helpers]
    if not names:
        return ""
    if name not in names:
        return names[0]
    return names[(names.index(name) + 1) % len(names)]


# ---- the router ----------------------------------------------------------------------

class Router:
    """Rings the family for one call, until someone answers, they hang up, or nobody does.

    The window tells it when someone has answered (answered_by) or they hung up (stop),
    and asks for status() every moment to show whose phone is ringing.
    """

    def __init__(self, cfg: dict, call_id: str, call_key: str, words: dict, helpers: list[dict],
                 route: str, ring_seconds: int, ring=ring, notify=publish, turns: Turns | None = None,
                 clock=time.monotonic, tick: float = 0.5):
        self.cfg, self.words = cfg, words
        self.call_id, self.call_key = call_id, call_key
        self.helpers, self.route = helpers, route
        self.ring_seconds = ring_seconds
        self._ring, self._notify, self.turns, self.clock = ring, notify, turns, clock
        self.tick = tick
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self.ringing: list[str] = []     # whose phone is ringing now
        self.rung: list[str] = []        # everyone rung so far
        self.failed: list[str] = []      # couldn't be rung (no internet?)
        self.answered = ""
        self.result = ""                 # "", "answered", "noanswer", "stopped", "failed"
        self.thread: threading.Thread | None = None

    # -- control, from the window --

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def answered_by(self, name: str) -> None:
        with self._lock:
            if self.result:
                return
            names = [h["name"] for h in self.helpers]
            self.answered = name if name in names else ""
            self.result = "answered"
            self.ringing = []
        self._wake.set()

    def stop(self) -> None:
        with self._lock:
            if self.result:
                return
            self.result = "stopped"
            self.ringing = []
        self._wake.set()

    def status(self) -> dict:
        with self._lock:
            return {"ringing": list(self.ringing), "rung": list(self.rung), "answered": self.answered,
                    "result": self.result, "route": self.route}

    # -- the ringing itself --

    def link(self, helper: dict) -> str:
        return call_link(self.cfg, self.call_id, self.call_key, to=helper["name"])

    def _ring_one(self, helper: dict) -> bool:
        try:
            self._ring(self.cfg, helper, self.link(helper), self.words)
        except RingError as e:
            print("Couldn't ring", helper["name"], e)
            with self._lock:
                self.failed.append(helper["name"])
            return False
        with self._lock:
            self.rung.append(helper["name"])
        return True

    def _wait(self, seconds: float) -> bool:
        """Wait while their phone rings. True if the call was answered or stopped meanwhile."""
        deadline = self.clock() + seconds
        while True:
            if self.result:
                return True
            left = deadline - self.clock()
            if left <= 0:
                return False
            self._wake.wait(min(left, self.tick))

    def run(self) -> None:
        people = order(self.helpers, self.route, self.turns.next_name() if self.turns else "")
        if self.route == "together":
            with self._lock:
                self.ringing = [h["name"] for h in people]
            ok = [self._ring_one(h) for h in people]
            if any(ok):
                self._wait(TOGETHER_SECONDS if len(people) > 1 else ONE_PERSON_SECONDS)
        else:
            seconds = self.ring_seconds if len(people) > 1 else ONE_PERSON_SECONDS
            for h in people:
                if self.result:
                    break
                with self._lock:
                    self.ringing = [h["name"]]
                if self._ring_one(h) and self._wait(seconds):
                    break
        with self._lock:
            if not self.result:
                self.result = "noanswer" if self.rung else "failed"
            self.ringing = []
            result, answered = self.result, self.answered
        self._remember_turn(people, answered)
        self._tell_the_others(result, answered)

    def _remember_turn(self, people: list[dict], answered: str) -> None:
        if not self.turns or self.route != "rotate" or len(self.helpers) < 2 or not people:
            return
        # Next call starts after whoever took this one, or after whoever this one started with.
        self.turns.set_next(after(self.helpers, answered or people[0]["name"]))

    def _tell_the_others(self, result: str, answered: str) -> None:
        for h in self.helpers:
            if h["name"] in self.rung and h["name"] != answered:
                try:
                    self._notify(self.cfg, missed_message(self.cfg, h, self.words, answered, result))
                except RingError:
                    pass
