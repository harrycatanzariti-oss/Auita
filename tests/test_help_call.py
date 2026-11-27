"""Call for help: the help call list, ringing the helper, and the pages involved."""
import json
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
    assert cfg["help"] == {"viewer_url": config.DEFAULT_VIEWER_URL,
                           "ntfy_server": config.DEFAULT_NTFY_SERVER}
    cfg = config.validate({"help": {"viewer_url": "https://family.example/help",
                                    "ntfy_server": "https://ntfy.example/"}})
    assert cfg["help"] == {"viewer_url": "https://family.example/help/",
                           "ntfy_server": "https://ntfy.example"}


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


def test_im_stuck_asks_who_to_call():
    r = brain().hear("I'm stuck")
    assert r.help and not r.call_helper and "Who would you like to call" in r.reply


def test_im_stuck_with_one_helper_calls_them():
    r = brain([{**CONTACTS[0], "helper": True}]).hear("I'm stuck")
    assert r.call_helper == "Mary"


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
    assert b.hear("sono bloccato").help
    assert b.hear("mostra lo schermo a Mary").call_helper == "Mary"


# ---- the server --------------------------------------------------------------------

class Phone:
    def __init__(self, fail=False):
        self.rang, self.fail = [], fail

    def __call__(self, cfg, helper, link, words, test=False):
        if self.fail:
            raise calls.RingError("down")
        self.rang.append((helper["name"], link, test))


@pytest.fixture
def server(tmp_path):
    path = tmp_path / "config.json"
    config.save({"person_name": "Nonno", "shortcuts": SHORTCUTS, "contacts": HELPERS}, path)
    phone = Phone()
    s = AiutaServer(port=0, cfg_path=path, runner=actions.Runner(dry_run=True), ring=phone)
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
    assert info["ui"]["help_title"] == "Stuck? Call for help"


def test_help_call_rings_the_helper_and_moves_the_window(server):
    status, raw = call(server, "/api/help/call", {"name": "mary", "call": CODE_A, "key": CODE_B})
    assert status == 200
    name, link, test = server.phone.rang[-1]
    assert name == "Mary" and not test
    assert link == json.loads(raw)["link"] and f"#call={CODE_A}&key={CODE_B}&from=Nonno" in link
    assert server.compact_calls == [True]
    assert call(server, "/api/help/window", {"compact": False})[0] == 200
    assert server.compact_calls == [True, False]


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


def test_help_call_says_when_it_couldnt_ring(server):
    server.ring = Phone(fail=True)
    status, raw = call(server, "/api/help/call", {"name": "Mary", "call": CODE_A, "key": CODE_B})
    assert status == 502 and "couldn't ring Mary" in json.loads(raw)["reply"]
    assert server.compact_calls == []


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
