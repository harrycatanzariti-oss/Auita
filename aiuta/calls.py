"""Call for help: a relative sees their screen and talks them through it.

Like Be My Eyes, but for the computer. A family member puts a handful of people
on the "help call list" in setup. When they're stuck, they press that person's
picture (or say "I'm stuck"), and:

  1. Aiuta's window starts sharing the screen and the microphone, and waits.
  2. The helper's phone rings, through the free ntfy app (https://ntfy.sh).
     No account is needed: each helper has their own private, unguessable
     ringing code, made in setup.
  3. They press Answer and the help page opens in their browser (phone or
     computer). They see the screen live and they can both talk.
  4. Either of them presses Hang up, or Aiuta's big red button, and it stops.

The picture and sound go straight between the two browsers (WebRTC). Nothing
is recorded, and nobody can connect unless Aiuta rang them: every call has its
own random code, which stops working when the call ends.

This file only builds the links and sends the ring. The calling itself lives
in the window (aiuta/web/index.html) and the help page (aiuta/web/help/).
"""
from __future__ import annotations

import json
import re
import urllib.request
from urllib.parse import urlencode

from . import config

CODE = re.compile(r"[A-Za-z0-9_-]{16,64}")


class RingError(Exception):
    pass


def call_link(cfg: dict, call_id: str, call_key: str) -> str:
    """The page the helper opens to see this call."""
    params = {"call": call_id, "key": call_key, "from": cfg["person_name"]}
    return cfg["help"]["viewer_url"] + "#" + urlencode(params)


def join_link(cfg: dict, helper: dict) -> str:
    """Sent once to a helper: how to get the calls on their phone or computer."""
    params = {"ring": helper["ring"], "from": cfg["person_name"]}
    if cfg["help"]["ntfy_server"] != config.DEFAULT_NTFY_SERVER:
        params["server"] = cfg["help"]["ntfy_server"]
    return cfg["help"]["viewer_url"] + "#" + urlencode(params)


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


def ring(cfg: dict, helper: dict, link: str, words: dict, test: bool = False, post=None) -> None:
    """Ring the helper's phone. Raises RingError if it couldn't be sent."""
    msg = ring_message(cfg, helper, link, words, test)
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


def initials(name: str) -> str:
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:1].upper()
    return (parts[0][:1] + parts[-1][:1]).upper()
