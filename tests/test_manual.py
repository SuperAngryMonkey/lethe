import os, sys, json, datetime as dt
os.environ.setdefault("LETHE_PROVIDER", "m365")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
import server as s

OC = "List-Unsubscribe=One-Click"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "HOME", tmp_path)
    monkeypatch.setattr(s, "SCANS", tmp_path / "scans")
    monkeypatch.setattr(s, "AUDIT", tmp_path / "audit.log")
    monkeypatch.setattr(s, "MANUAL_FILE", tmp_path / "manual_unsubscribe.json")
    monkeypatch.setattr(s, "DECISIONS_FILE", tmp_path / "decisions.json")
    monkeypatch.setattr(s, "REVIEWS", tmp_path / "reviews")
    monkeypatch.setattr(s, "PROVIDER", "m365")
    monkeypatch.setattr(s, "M365_CLIENT_ID", "x")
    return tmp_path


def msg(addr, lu, lup="", lid="", name="", when="2026-12-01T00:00:00+00:00"):
    return dict(addr=addr, name=name, when=when, lu=lu, lup=lup, lid=lid)


def scan(monkeypatch, msgs):
    monkeypatch.setattr(s, "_m365_messages", lambda since: iter(msgs))
    return s.lethe_scan(days=30)


MSGS = [
    msg("news@link.com", "<https://link.com/u?t=1>", lid='"Link News" <news.link.com>', name="Link News"),
    msg("a@oneclick.com", "<https://oneclick.com/u>", lup=OC, lid="<a.oneclick.com>"),
    msg("m@mailto.com", "<mailto:u@mailto.com>"),
    msg("plain@nolist.com", ""),
    msg("postal@btrzt.com", "<https://btrzt.com/u>", name="U.S. Postal"),  # flagged
]


def test_parse_list_id():
    assert s.parse_list_id('"Link News" <news.link.com>') == "news.link.com"
    assert s.parse_list_id("<list-id.example.com>") == "list-id.example.com"
    assert s.parse_list_id("bare.example.com") == "bare.example.com"
    assert s.parse_list_id("") == ""


def test_scan_records_only_link_senders(home, monkeypatch):
    r = scan(monkeypatch, MSGS)
    assert r["manual_new"] == 1
    e = json.loads((home / "manual_unsubscribe.json").read_text())
    assert list(e) == ["news@link.com"]
    assert e["news@link.com"] | {"first_seen": None} == dict(
        addr="news@link.com", name="Link News", list_id="news.link.com", url="https://link.com/u?t=1",
        reason="only a web link: needs a click-through or login", flags=[], first_seen=None,
        done=False, done_at=None)
    assert e["news@link.com"]["first_seen"] == dt.datetime.now(dt.timezone.utc).date().isoformat()
    assert oct((home / "manual_unsubscribe.json").stat().st_mode & 0o777) == "0o600"


def test_manual_file_is_not_mistaken_for_a_scan(home, monkeypatch):
    r = scan(monkeypatch, MSGS)
    assert s._scan_path(None).stem == r["scan_id"]


def test_rescan_keeps_first_seen_and_done_and_takes_newest_link(home, monkeypatch):
    scan(monkeypatch, MSGS)
    p = home / "manual_unsubscribe.json"
    e = json.loads(p.read_text())
    e["news@link.com"]["first_seen"] = "2026-01-02"
    p.write_text(json.dumps(e))
    s.lethe_manual_done(["news@link.com"])
    r = scan(monkeypatch, [msg("news@link.com", "<https://link.com/u?t=2>", lid="<news.link.com>")])
    assert r["manual_new"] == 0
    e = json.loads(p.read_text())["news@link.com"]
    assert (e["first_seen"], e["done"], e["url"]) == ("2026-01-02", True, "https://link.com/u?t=2")


def test_list_and_done_tools(home, monkeypatch):
    scan(monkeypatch, MSGS + [msg("b@other.com", "<https://other.com/u>", name="Other")])
    out = s.lethe_manual_list()
    assert out["pending"] == 2 and out["done"] == 0
    assert [x["addr"] for x in out["entries"]] == ["b@other.com", "news@link.com"]
    assert s.lethe_manual_list(query="NEWS.link")["matched"] == 1  # list id, case-insensitive
    r = s.lethe_manual_done(["News@Link.com", "ghost@x.com"])
    assert r == dict(updated=["news@link.com"], not_found=["ghost@x.com"], pending=1)
    assert [x["addr"] for x in s.lethe_manual_list()["entries"]] == ["b@other.com"]
    both = s.lethe_manual_list(include_done=True)["entries"]
    assert [x["addr"] for x in both] == ["b@other.com", "news@link.com"]  # pending first
    assert both[1]["done"] and both[1]["done_at"]
    s.lethe_manual_done(["news@link.com"], done=False)
    assert s.lethe_manual_list()["pending"] == 2
    events = [json.loads(l)["event"] for l in (home / "audit.log").read_text().splitlines()]
    assert events.count("manual_done") == 1 and events.count("manual_reopen") == 1


def test_failed_unsubscribe_is_recorded(home, monkeypatch):
    scan(monkeypatch, MSGS)
    monkeypatch.setattr(s, "_request", lambda url, post: (False, "HTTP 403") if "oneclick" in url else (True, "HTTP 200"))
    r = s.lethe_unsubscribe(["a@oneclick.com"], confirm=True)
    assert r["summary"] == {"failed": 1} and r["manual_new"] == 1
    e = s.lethe_manual_list()["entries"]
    a = next(x for x in e if x["addr"] == "a@oneclick.com")
    assert a["url"] == "https://oneclick.com/u" and a["list_id"] == "a.oneclick.com"
    assert a["reason"] == "automatic unsubscribe failed: HTTP 403"


def test_successful_and_dry_run_unsubscribe_record_nothing(home, monkeypatch):
    scan(monkeypatch, MSGS)
    monkeypatch.setattr(s, "_request", lambda url, post: (True, "HTTP 200"))
    assert s.lethe_unsubscribe(["a@oneclick.com"])["dry_run"]
    assert s.lethe_unsubscribe(["a@oneclick.com"], confirm=True)["manual_new"] == 0
    assert [x["addr"] for x in s.lethe_manual_list()["entries"]] == ["news@link.com"]


def test_empty_list(home):
    assert s.lethe_manual_list() == dict(pending=0, done=0, matched=0, offset=0, entries=[], more=False)
