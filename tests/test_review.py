import os, sys, json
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


# One address, three newsletters (the TLDR shape), plus ordinary senders.
MSGS = [
    msg("dan@tldr.com", "<https://tldr.com/u?l=ai&t=1>", OC, "<ai.tldr.com>", "TLDR AI", "2026-12-01T00:00:00+00:00"),
    msg("dan@tldr.com", "<https://tldr.com/u?l=ai&t=2>", OC, "<ai.tldr.com>", "TLDR AI", "2026-12-03T00:00:00+00:00"),
    msg("dan@tldr.com", "<https://tldr.com/u?l=dev>", OC, "<dev.tldr.com>", "TLDR Dev", "2026-12-02T00:00:00+00:00"),
    msg("dan@tldr.com", "<https://tldr.com/u?l=it>", OC, "<it.tldr.com>", "TLDR IT", "2026-11-30T00:00:00+00:00"),
    msg("a@oneclick.com", "<https://oneclick.com/u>", OC, "<a.oneclick.com>", "One Click"),
    msg("postal@btrzt.com", "<https://btrzt.com/u>", OC, name="U.S. Postal"),
] + [msg("bills@nolist.com", "", name="No List") for _ in range(4)]


def scan(monkeypatch):
    monkeypatch.setattr(s, "_m365_messages", lambda since: iter(MSGS))
    return s.lethe_scan(days=30)


def sender(addr):
    sc, _ = s._load_scan(None)
    return next(r for r in sc["senders"] if r["addr"] == addr)


def test_scan_keeps_every_list_with_its_newest_link(home, monkeypatch):
    scan(monkeypatch)
    lists = sender("dan@tldr.com")["lists"]
    assert [l["list_id"] for l in lists] == ["ai.tldr.com", "dev.tldr.com", "it.tldr.com"]
    assert lists[0]["url"].endswith("t=2")
    assert all(l["method"] == "one-click" for l in lists)


def test_unsubscribe_posts_to_every_list_and_records_decision(home, monkeypatch):
    scan(monkeypatch)
    hit = []
    monkeypatch.setattr(s, "_request", lambda url, post: (hit.append(url), (True, "200"))[1])
    res = s.lethe_unsubscribe(["dan@tldr.com"], confirm=True)
    assert len(hit) == 3
    assert res["results"][0]["status"] == "unsubscribed (3 lists)"
    assert s._decisions_load()["dan@tldr.com"]["status"] == "unsubscribed"


def test_partial_failure_is_reported(home, monkeypatch):
    scan(monkeypatch)
    monkeypatch.setattr(s, "_request", lambda url, post: (("dev" not in url), "x"))
    res = s.lethe_unsubscribe(["dan@tldr.com"], confirm=True)
    assert res["results"][0]["status"] == "partial: 2 of 3 lists"
    assert res["summary"] == {"partial": 1}


def test_old_scans_without_lists_still_work(home):
    r = dict(addr="x@y.com", method="one-click", targets={"https": ["https://y.com/u"], "mailto": []})
    assert [l["url"] for l in s._list_targets(r, False)] == ["https://y.com/u"]


def test_parse_review_text():
    text = """lethe review 20261213-095848 decisions
JUNK (2):
800PG postal@vbmiu.com
geffrey@outlook.com

UNSUB (1):
800PG email@splashtop.com
UNSUB-ALL-LISTS (1):
800PG dan@tldrnewsletter.com
RULE-DELETE (2):
800PG Regain
800PG announcements@provantage.com
WAIT (1):
park hello@heyrosie.com"""
    p = s.parse_review_text(text)
    assert p["junk"] == ["postal@vbmiu.com", "geffrey@outlook.com"]
    assert p["unsub"] == ["email@splashtop.com", "dan@tldrnewsletter.com"]
    assert p["rule"] == ["announcements@provantage.com"]  # "Regain" has no address: dropped
    assert p["wait"] == ["hello@heyrosie.com"]


def test_review_sections(home, monkeypatch):
    scan(monkeypatch)
    sc, _ = s._load_scan(None)
    # dan was unsubscribed before his newest mail, so he shows as still mailing
    s._decisions_save({"dan@tldr.com": {"status": "unsubscribed", "since": "2026-12-02"}})
    data = s._review_data(sc, s._decisions_load())
    assert [r["addr"] for r in data["flagged"]] == ["postal@btrzt.com"]
    assert [r["addr"] for r in data["new"]] == ["a@oneclick.com"]
    assert [r["addr"] for r in data["still"] + data["quiet"]] == ["dan@tldr.com"]
    assert [r["addr"] for r in data["nohdr"]] == ["bills@nolist.com"]


def test_review_writes_page_and_skips_decided(home, monkeypatch):
    scan(monkeypatch)
    s._decide("a@oneclick.com", "keep", "One Click")
    out = s.lethe_review(include_html=True)
    assert out["counts"]["new"] == 1  # dan; a@oneclick.com is kept
    page = (home / "reviews" / f"{out['scan_id']}.html").read_text()
    assert page == out["html"]
    assert "Copy decisions" in page and '"dan@tldr.com"' in page
    assert "__DATA__" not in page and "</script>" in page


def test_review_escapes_script_close(home):
    data = dict(scan_id="20261213-000000", scan_day="2026-12-13", provider="m365", days=14, messages=1,
                senders=1, list_senders=1, kept=0, flagged=[], still=[], quiet=[], nohdr=[],
                new=[dict(addr="x@y.com", name="</script><b>", count=1, last="2026-12-01", method="one-click", lists=1)])
    page = s._render_review(data)
    assert page.count("</script>") == 1


def test_apply_review(home, monkeypatch):
    scan(monkeypatch)
    hit = []
    monkeypatch.setattr(s, "_request", lambda url, post: (hit.append(url), (True, "200"))[1])
    text = "KEEP (1):\na@oneclick.com\n\nUNSUB (1):\ndan@tldr.com\n\nJUNK (1):\npostal@btrzt.com\n\nRULE-DELETE (1):\nbills@nolist.com"
    plan = s.lethe_apply_review(text)
    assert plan["dry_run"] and not hit and not s._decisions_load()
    done = s.lethe_apply_review(text, confirm=True)
    assert len(hit) == 3
    d = s._decisions_load()
    assert {k: v["status"] for k, v in d.items()} == {
        "a@oneclick.com": "keep", "dan@tldr.com": "unsubscribed", "postal@btrzt.com": "junk", "bills@nolist.com": "rule"}
    assert done["for_your_mail_app"] == {"junk": ["postal@btrzt.com"], "rule_to_deleted_items": ["bills@nolist.com"]}


def test_apply_review_rejects_junk_text(home):
    assert "error" in s.lethe_apply_review("hello there")
