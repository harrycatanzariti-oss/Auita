"""Call for help: the help call list, ringing the helper, and the pages involved."""
import json
import time
import urllib.request

import pytest

from aiuta import actions, calls, config, i18n
from aiuta.brain import Brain
from aiuta.server import AiutaServer

from test_core import CONTACTS, SHORTCUTS, call

HELPERS = [
    {**CONTACTS[0], "helper": True},                 # Mary
    {"name": "Luca Rossi", "phone": "+39 333 765 4321", "helper": True},
    CONTACTS[1],                                     # Marco: not a helper
]
CODE_A = "aiutaAbCdEfGhIjKlMnOpQrStUv"
CODE_B = "KeYkEyKeYkEyKeYkEyKeYkEy"


def cfg_with(contacts=HELPERS, **extra):
    return config.validate({"shortcuts": SHORTCUTS, "contacts": contacts, **extra})


# ---- settings ------------------------------------------------------------------

def test_helpers_get_a_private_ringing_code_that_stays_the_same():
    cfg = cfg_with()
    mary, luca, marco = cfg["contacts"]
    assert mary["helper"] and luca["helper"] and not marco["helper"]
    assert calls.CODE.fullmatch(mary["ring"]) and mary["ring"] != luca["ring"]
    again = config.validate(cfg)
    assert again["contacts"][0]["ring"] == mary["ring"]
    assert [h["name"] for h in config.helpers(cfg)] == ["Mary", "Luca Rossi"]


def test_at_most_six_helpers():
    many = [{"name": f"P{i}", "helper": True} for i in range(7)]
    with pytest.raises(config.ConfigError, match="Up to 6"):
        config.validate({"contacts": many})


def test_help_addresses_must_be_safe():
    cfg = config.validate({"help": {"viewer_url": "javascript:alert(1)", "ntfy_server": "ftp://x"}})
    assert cfg["help"]["viewer_url"] == config.DEFAULT_VIEWER_URL
    assert cfg["help"]["ntfy_server"] == config.DEFAULT_NTFY_SERVER
    cfg = config.validate({"help": {"viewer_url": "https://family.example/help",
                                    "ntfy_server": "https://ntfy.example/"}})
    assert cfg["help"]["viewer_url"] == "https://family.example/help/"
    assert cfg["help"]["ntfy_server"] == "https://ntfy.example"


def test_route_ring_time_and_button_are_cleaned():
    cfg = config.validate({})
    assert (cfg["help"]["route"], cfg["help"]["ring_seconds"], cfg["help"]["button"]) == ("rotate", 30, "F24")
    cfg = config.validate({"help": {"route": "together", "ring_seconds": "44", "button": "Pause"}})
    assert (cfg["help"]["route"], cfg["help"]["ring_seconds"], cfg["help"]["button"]) == ("together", 45, "Pause")
    cfg = config.validate({"help": {"route": "random", "ring_seconds": "soon", "button": "Delete"}})
    assert (cfg["help"]["route"], cfg["help"]["ring_seconds"], cfg["help"]["button"]) == ("rotate", 30, "")


# ---- links and the ring ----------------------------------------------------------

def test_call_and_join_links():
    cfg = cfg_with(person_name="Nonno Gino")
    link = calls.call_link(cfg, CODE_A, CODE_B)
    assert link == (config.DEFAULT_VIEWER_URL + f"#call={CODE_A}&key={CODE_B}&from=Nonno+Gino")
    mary = cfg["contacts"][0]
    assert calls.join_link(cfg, mary).endswith(f"#ring={mary['ring']}&from=Nonno+Gino")
    cfg["help"]["ntfy_server"] = "https://ntfy.example"
    assert "server=https%3A%2F%2Fntfy.example" in calls.join_link(cfg, mary)


def test_ring_sends_an_urgent_notification_in_their_language():
    cfg = cfg_with(language="it", person_name="Nonno")
    mary = cfg["contacts"][0]
    sent = []
    calls.ring(cfg, mary, "https://x/#call=1", i18n.get("it").data["text"], post=sent.append)
    req = sent[0]
    assert req.full_url == "https://ntfy.sh" and req.get_method() == "POST"
    msg = json.loads(req.data)
    assert msg["topic"] == mary["ring"] and msg["priority"] == 5
    assert msg["title"] == "Nonno ha bisogno di te"
    assert msg["click"] == "https://x/#call=1"
    assert msg["actions"][0] == {"action": "view", "label": "Rispondi", "url": "https://x/#call=1",
                                 "clear": True}


def test_ring_failure_is_reported():
    def broken(req):
        raise OSError("no internet")
    cfg = cfg_with()
    with pytest.raises(calls.RingError):
        calls.ring(cfg, cfg["contacts"][0], "https://x", i18n.get("en").data["text"], post=broken)


def test_initials():
    assert calls.initials("Mary") == "M"
    assert calls.initials("luca  de rossi") == "LR"
    assert calls.initials("") == "?"


# ---- what they say ---------------------------------------------------------------

def brain(contacts=HELPERS, lang="en"):
    return Brain(cfg_with(contacts, language=lang), runner=actions.Runner(dry_run=True))


@pytest.mark.parametrize("said", ["I'm stuck", "call the family", "I need help"])
def test_im_stuck_calls_the_family(said):
    r = brain().hear(said)
    assert r.call_family and not r.call_helper and "Calling the family" in r.reply


def test_im_stuck_without_helpers_opens_remote_help_as_before():
    b = brain(CONTACTS)
    assert b.hear("I'm stuck").ran == "Get help"
    assert b.runner.log[-1] == ("remote_help", "rustdesk.exe")


@pytest.mark.parametrize("said", ["show Mary my screen", "call Mary for help", "help call Mary"])
def test_asking_a_helper_by_name(said):
    r = brain().hear(said)
    assert r.call_helper == "Mary", said


def test_plain_call_still_opens_whatsapp():
    b = brain()
    r = b.hear("call Mary")
    assert not r.call_helper and b.runner.log[-1][1].startswith("whatsapp://send?phone=61412345678")


def test_only_helpers_can_be_help_called():
    r = brain().hear("show Marco my screen")
    assert not r.call_helper and "isn't on your help list" in r.reply


def test_italian_help():
    b = brain(lang="it")
    assert b.hear("sono bloccato").call_family
    assert b.hear("chiama la famiglia").call_family
    assert b.hear("mostra lo schermo a Mary").call_helper == "Mary"


# ---- the server --------------------------------------------------------------------

class Phone:
    def __init__(self, fail=False):
        self.rang, self.fail, self.notes = [], fail, []

    def __call__(self, cfg, helper, link, words, test=False):
        if self.fail:
            raise calls.RingError("down")
        self.rang.append((helper["name"], link, test))

    def notify(self, cfg, msg):
        self.notes.append(msg)


@pytest.fixture
def server(tmp_path):
    path = tmp_path / "config.json"
    config.save({"person_name": "Nonno", "shortcuts": SHORTCUTS, "contacts": HELPERS}, path)
    phone = Phone()
    s = AiutaServer(port=0, cfg_path=path, runner=actions.Runner(dry_run=True), ring=phone,
                    notify=phone.notify)
    s.compact_calls = []
    s.compact = s.compact_calls.append
    s.phone = phone
    s.start()
    yield s
    s.stop()


def test_window_lists_helpers_and_keeps_them_out_of_the_tiles(server):
    info = json.loads(call(server, "/api/ui")[1])
    assert info["helpers"] == [{"name": "Mary", "initials": "M"}, {"name": "Luca Rossi", "initials": "LR"}]
    labels = [t["label"] for t in info["tiles"]]
    assert "Call Marco" in labels and "Call Mary" not in labels
    assert info["ui"]["call_family"] == "Call family" and info["poke_key"] == "F23"


def wait_for(fn, seconds=3):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(0.02)
    return False


def status(server):
    return json.loads(call(server, "/api/help/status")[1])


def test_calling_one_helper_by_name(server):
    status_code, raw = call(server, "/api/help/call", {"name": "mary", "call": CODE_A, "key": CODE_B})
    assert status_code == 200 and json.loads(raw)["helpers"] == ["Mary"]
    assert wait_for(lambda: server.phone.rang)
    name, link, test = server.phone.rang[-1]
    assert name == "Mary" and not test
    assert f"#call={CODE_A}&key={CODE_B}&from=Nonno&to=Mary" in link
    assert server.compact_calls == [True]
    assert status(server)["ringing"] == ["Mary"]
    call(server, "/api/help/answered", {"who": "Mary"})
    assert wait_for(lambda: status(server)["result"] == "answered")
    call(server, "/api/help/stop", {})
    assert server.compact_calls == [True, False]
    assert status(server)["result"] == "answered"  # hanging up afterwards doesn't change who took it


def test_calling_the_family_takes_turns(server):
    call(server, "/api/help/call", {"call": CODE_A, "key": CODE_B})
    assert wait_for(lambda: server.phone.rang)
    assert server.phone.rang[0][0] == "Mary"      # first call: first on the list
    call(server, "/api/help/answered", {"who": "Mary"})
    assert wait_for(lambda: server.router.thread and not server.router.thread.is_alive())
    call(server, "/api/help/call", {"call": CODE_B, "key": CODE_A})
    assert wait_for(lambda: len(server.phone.rang) == 2)
    assert server.phone.rang[1][0] == "Luca Rossi"  # next call starts with the next person
    call(server, "/api/help/stop", {})
    assert wait_for(lambda: server.phone.notes)
    assert server.phone.notes[-1]["message"] == "Nonno hung up." and server.phone.notes[-1]["priority"] == 2


@pytest.mark.parametrize("body", [
    {"name": "Marco", "call": CODE_A, "key": CODE_B},        # not on the help list
    {"name": "Mary", "call": "short", "key": CODE_B},        # bad codes
    {"name": "Mary", "call": CODE_A, "key": "has spaces in it!!"},
])
def test_help_call_refuses_bad_requests(server, body):
    assert call(server, "/api/help/call", body)[0] == 400
    assert not server.phone.rang


def test_help_call_needs_the_key(server):
    assert call(server, "/api/help/call", {"name": "Mary", "call": CODE_A, "key": CODE_B},
                key=False)[0] == 403


def test_help_call_says_when_it_couldnt_ring_anyone(server):
    server.ring = Phone(fail=True)
    assert call(server, "/api/help/call", {"call": CODE_A, "key": CODE_B})[0] == 200
    assert wait_for(lambda: status(server)["result"] == "failed")
    assert "couldn't ring anyone" in status(server)["reply"]


def test_invite_a_helper(server):
    r = json.loads(call(server, "/api/help/invite", {"name": "Mary", "how": "copy"})[1])
    mary = config.load(server.cfg_path)["contacts"][0]
    assert r["link"].endswith(f"#ring={mary['ring']}&from=Nonno") and r["link"] in r["text"]
    r = json.loads(call(server, "/api/help/invite", {"name": "Mary", "how": "email"})[1])
    assert r["ran"] == "Mary" and "mail.google.com" in server.runner.log[-1][1]
    assert "ring%3D" in server.runner.log[-1][1]
    r = json.loads(call(server, "/api/help/invite", {"name": "Mary", "how": "test"})[1])
    assert "Rang Mary" in r["reply"] and server.phone.rang[-1][2] is True
    status, raw = call(server, "/api/help/invite", {"name": "Marco", "how": "copy"})
    assert status == 400 and b"Save first" in raw


def test_helper_page_and_its_files_are_public(server):
    for path, kind in [("/help/", "text/html"), ("/peerjs.min.js", "javascript"),
                       ("/aiuta.css", "text/css"), ("/geist.woff2", "font/woff2"),
                       ("/locales/it.json", "application/json")]:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}{path}") as r:
            assert r.status == 200 and kind in r.headers["Content-Type"], path
    assert call(server, "/locales/../config.json", key=False)[0] in (403, 404)
    assert call(server, "/locales/xx.json", key=False)[0] == 403


def test_saving_keeps_ringing_codes(server):
    data = json.loads(call(server, "/api/config")[1])["config"]
    before = [c["ring"] for c in data["contacts"]]
    assert call(server, "/api/config", data)[0] == 200
    after = [c["ring"] for c in config.load(server.cfg_path)["contacts"]]
    assert before == after


def test_every_language_has_the_helper_page():
    en = i18n.get("en").data["helper_page"]
    for lang in i18n.available():
        assert set(i18n.get(lang).data["helper_page"]) == set(en), lang


def test_window_shares_the_whole_screen_without_asking(tmp_path):
    from aiuta import launcher
    cmd = launcher.window_command("msedge.exe", "http://x", tmp_path, "it")
    assert "--auto-select-desktop-capture-source=Schermo intero" in cmd


# ---- the router, on its own ------------------------------------------------------------

class Clock:
    """Time that jumps forward 10 seconds each time it's read, so ringing goes quickly."""
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 10
        return self.t


def router(route, helpers=None, answer_on=None, fail=(), turns=None):
    cfg = cfg_with(person_name="Nonno")
    people = helpers or [h for h in cfg["contacts"] if h["helper"]] + [
        {"name": "Zia", "ring": "aiuta-zzzzzzzzzzzzzzzzzzzzzz", "helper": True}]
    rang, notes = [], []
    r = None

    def ring_(cfg, h, link, words, test=False):
        if h["name"] in fail:
            raise calls.RingError("down")
        rang.append(h["name"])
        if answer_on and h["name"] == answer_on[0]:
            r.answered_by(answer_on[1])

    r = calls.Router(cfg, CODE_A, CODE_B, i18n.get("en").data["text"], people, route, 30,
                     ring=ring_, notify=lambda cfg, m: notes.append(m), turns=turns, clock=Clock(), tick=0)
    r.run()
    return r, rang, notes


def test_one_at_a_time_until_someone_answers():
    r, rang, notes = router("in_order", answer_on=("Luca Rossi", "Luca Rossi"))
    assert rang == ["Mary", "Luca Rossi"] and r.result == "answered" and r.answered == "Luca Rossi"
    assert [n["topic"] for n in notes] == [r.helpers[0]["ring"]]  # Mary hears it's handled
    assert notes[0]["message"] == "Luca Rossi answered, so it's taken care of."


def test_an_earlier_person_can_still_answer():
    # Mary was rung first; she picks up while Luca's phone is ringing.
    r, rang, notes = router("in_order", answer_on=("Luca Rossi", "Mary"))
    assert r.answered == "Mary" and [n["topic"] for n in notes] == [r.helpers[1]["ring"]]


def test_nobody_answers():
    r, rang, notes = router("in_order")
    assert rang == ["Mary", "Luca Rossi", "Zia"] and r.result == "noanswer"
    assert len(notes) == 3 and "Nobody answered" in notes[0]["message"]


def test_everyone_at_once():
    r, rang, notes = router("together", answer_on=("Zia", "Zia"))
    assert rang == ["Mary", "Luca Rossi", "Zia"] and r.answered == "Zia" and len(notes) == 2


def test_skips_people_who_cant_be_rung():
    r, rang, _ = router("in_order", fail=("Mary",), answer_on=("Luca Rossi", "Luca Rossi"))
    assert rang == ["Luca Rossi"] and r.failed == ["Mary"] and r.result == "answered"
    r, rang, _ = router("in_order", fail=("Mary", "Luca Rossi", "Zia"))
    assert r.result == "failed"


def test_round_robin_takes_turns(tmp_path):
    turns = calls.Turns(tmp_path / "turns.json")
    firsts = []
    for _ in range(4):
        r, rang, _ = router("rotate", answer_on=(None, None), turns=turns)
        firsts.append(rang[0])
    assert firsts == ["Mary", "Luca Rossi", "Zia", "Mary"]
    # After Zia takes a call, the next one starts with whoever comes after her.
    router("rotate", answer_on=("Zia", "Zia"), turns=turns)
    assert turns.next_name() == "Mary"


def test_hanging_up_stops_the_ringing():
    cfg = cfg_with()
    rang = []
    r = None

    def ring_(cfg, h, link, words, test=False):
        rang.append(h["name"])
        r.stop()

    r = calls.Router(cfg, CODE_A, CODE_B, i18n.get("en").data["text"], config.helpers(cfg), "in_order",
                     30, ring=ring_, notify=lambda c, m: None, clock=Clock(), tick=0)
    r.run()
    assert rang == ["Mary"] and r.result == "stopped"


def test_poke_key_never_clashes_with_the_button():
    from aiuta import button
    assert button.poke_key("F24") == "F23" and button.poke_key("F23") == "F22"
