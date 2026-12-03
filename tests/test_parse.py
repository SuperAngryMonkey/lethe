import os, sys
os.environ.setdefault("LETHE_PROVIDER", "m365")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import server as s

def test_basic():
    t = s.parse_list_unsubscribe("<mailto:u@x.com?subject=unsub>, <https://x.com/u?a=1&amp;b=2>")
    assert t["https"] == ["https://x.com/u?a=1&b=2"] and t["mailto"] == ["mailto:u@x.com?subject=unsub"]

def test_rfc2047():
    v = "=?us-ascii?Q?=3Chttps=3A=2F=2Furl=2Earbys=2Ecom=2Fv1=3Fq=3D1=3E?="
    assert s.parse_list_unsubscribe(v)["https"] == ["https://url.arbys.com/v1?q=1"]

def test_bare_url_and_http_rejected():
    assert s.parse_list_unsubscribe("http://reg.avs4you.com/u")["https"] == []
    assert s.parse_list_unsubscribe("https://a.com/u")["https"] == ["https://a.com/u"]

def test_folded_whitespace():
    assert s.parse_list_unsubscribe("<https://a.com/x?c lef=1>")["https"] == ["https://a.com/x?clef=1"]

def test_one_click():
    assert s.is_one_click("List-Unsubscribe=One-Click")
    assert s.is_one_click("List-Unsubscribe = One-Click")
    assert not s.is_one_click("")

def test_flags():
    assert s.flags_for("postal@btrzt.com", ["U.S. Postal"], "<https://btrzt.com/u>")
    assert s.flags_for("x@ml.spartan.com", ["Spartan"], "<%%=CONCAT(CloudPagesURL(1))%%>")
    assert not s.flags_for("news@cnn.com", ["CNN"], "<https://cnn.com/u>")

def test_private_host_refused():
    ok, why = s._request("https://127.0.0.1/u", post=True)
    assert not ok and "public" in why
    ok, why = s._request("http://example.com/u", post=True)
    assert not ok
