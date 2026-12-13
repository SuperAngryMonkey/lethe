"""lethe: an MCP server that finds your mailing lists and unsubscribes from the ones you choose.

It reads message headers, nothing more. Microsoft 365 gets Mail.Read; Gmail gets
gmail.metadata, which cannot see message bodies at all. lethe never sends, moves,
or deletes mail. The one outbound action it takes is the unsubscribe request
itself, made to the address the sender put in its List-Unsubscribe header, and
only for senders you name, with confirm=true.

Configuration (environment):
  LETHE_PROVIDER            m365 | gmail                         (required)
  LETHE_HOME                state dir (token, scans, manual list, audit log)  default ~/.config/lethe
  LETHE_M365_CLIENT_ID      your Entra app's client ID           (m365)
  LETHE_M365_TENANT_ID      your tenant ID, or "organizations"   (m365)
  LETHE_GMAIL_CLIENT_SECRETS path to your Google OAuth desktop-client JSON (gmail)
  LETHE_WORKERS             parallel unsubscribe requests        default 6

Kill switch: create a file named DISABLED in LETHE_HOME, or set LETHE_DISABLED=1.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import email.header
import html
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from mcp.server.fastmcp import FastMCP

__version__ = "0.1.0"

PROVIDER = os.environ.get("LETHE_PROVIDER", "").strip().lower()
HOME = Path(os.environ.get("LETHE_HOME", Path.home() / ".config" / "lethe")).expanduser()
WORKERS = max(1, min(16, int(os.environ.get("LETHE_WORKERS", "6"))))
UA = f"lethe/{__version__} (+https://github.com/SuperAngryMonkey/lethe)"

M365_CLIENT_ID = os.environ.get("LETHE_M365_CLIENT_ID", "")
M365_TENANT_ID = os.environ.get("LETHE_M365_TENANT_ID", "organizations")
M365_SCOPES = ["https://graph.microsoft.com/Mail.Read"]
GMAIL_SECRETS = os.environ.get("LETHE_GMAIL_CLIENT_SECRETS", "")
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.metadata"]

TOKEN_FILE = HOME / "token.json"
FLOW_FILE = HOME / "pending_flow.json"
SCANS = HOME / "scans"
AUDIT = HOME / "audit.log"
MANUAL_FILE = HOME / "manual_unsubscribe.json"  # not in scans/: _scan_path globs that dir
DECISIONS_FILE = HOME / "decisions.json"  # every sender you have decided on: keep, unsubscribed, junk, rule, leave
REVIEWS = HOME / "reviews"

mcp = FastMCP("lethe")


# ---------------------------------------------------------------- utilities

def _home() -> None:
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    SCANS.mkdir(exist_ok=True, mode=0o700)


def _disabled() -> bool:
    return os.environ.get("LETHE_DISABLED") == "1" or (HOME / "DISABLED").exists()


def _audit(event: str, **kw) -> None:
    _home()
    rec = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "event": event, **kw}
    fd = os.open(AUDIT, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _write_private(path: Path, text: str) -> None:
    _home()
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)


def _check_provider() -> str | None:
    if PROVIDER not in ("m365", "gmail"):
        return "LETHE_PROVIDER must be set to 'm365' or 'gmail'."
    if PROVIDER == "m365" and not M365_CLIENT_ID:
        return "LETHE_M365_CLIENT_ID is not set. Register an Entra app (see README) and set it."
    if PROVIDER == "gmail" and not GMAIL_SECRETS:
        return "LETHE_GMAIL_CLIENT_SECRETS is not set. Point it at your Google OAuth desktop-client JSON."
    return None


def _http_json(url: str, token: str, tries: int = 8) -> dict:
    """GET JSON with retries on throttling. Gmail signals per-user quota with 403
    ("Quota exceeded ... per minute per user" / rateLimitExceeded), not only 429."""
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = ""
            if e.code == 403:
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    body = ""
            throttled = e.code in (429, 500, 502, 503, 504) or (
                e.code == 403 and re.search(r"quota|rateLimit|userRateLimit", body, re.I))
            if throttled and attempt < tries - 1:
                wait = float(e.headers.get("Retry-After") or min(60, 2 ** (attempt + 1)))
                time.sleep(wait)
                continue
            if body:
                raise RuntimeError(f"HTTP {e.code}: {body[:300]}") from e
            raise
    raise RuntimeError("unreachable")


# ---------------------------------------------------------------- header parsing

def parse_list_unsubscribe(value: str) -> dict:
    """Return {'https': [...], 'mailto': [...]} from a List-Unsubscribe header (RFC 2369)."""
    if not value:
        return {"https": [], "mailto": []}
    try:
        value = str(email.header.make_header(email.header.decode_header(value)))
    except Exception:
        pass
    value = html.unescape(value)
    items = re.findall(r"<\s*([^>]+?)\s*>", value) or [v.strip() for v in value.split(",")]
    out = {"https": [], "mailto": []}
    for it in items:
        it = re.sub(r"\s+", "", it)
        low = it.lower()
        if low.startswith("https://"):
            out["https"].append(it)
        elif low.startswith("mailto:"):
            out["mailto"].append(it)
    return out


def parse_list_id(value: str) -> str:
    """The list identifier from a List-Id header (RFC 2919): the part in <...>, else the bare value."""
    if not value:
        return ""
    try:
        value = str(email.header.make_header(email.header.decode_header(value)))
    except Exception:
        pass
    m = re.search(r"<\s*([^>]+?)\s*>", value)
    return re.sub(r"\s+", "", m.group(1) if m else value)[:200]


def is_one_click(post_header: str) -> bool:
    return "list-unsubscribe=one-click" in (post_header or "").replace(" ", "").lower()


FREEMAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "aol.com", "icloud.com", "proton.me", "gmx.com"}
IMPERSONATION = re.compile(r"\b(u\.?s\.?\s*postal|usps|irs|internal revenue|social security|"
                           r"\bboi\b|beneficial ownership|dmv|fedex|dhl)\b", re.I)


def flags_for(addr: str, names: list[str], lu_raw: str) -> list[str]:
    """Cheap heuristics for senders whose unsubscribe link should not be touched."""
    f = []
    domain = addr.rsplit("@", 1)[-1]
    if domain in FREEMAIL:
        f.append("freemail sender with a mailing-list header")
    if any(IMPERSONATION.search(n or "") for n in names) and not domain.endswith((".gov", "usps.com", "fedex.com", "dhl.com")):
        f.append("display name looks like a government or carrier brand on an unrelated domain")
    if "%%" in (lu_raw or "") or "{{" in (lu_raw or ""):
        f.append("unsubscribe header contains an unrendered template (sender's mail is broken)")
    return f


# ---------------------------------------------------------------- SSRF-safe requests

def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            return False
    return True


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        p = urllib.parse.urlparse(newurl)
        if p.scheme != "https" or not p.hostname or not _public_host(p.hostname):
            raise urllib.error.URLError(f"refused redirect to {p.scheme}://{p.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SafeRedirect)


def _request(url: str, post: bool) -> tuple[bool, str]:
    p = urllib.parse.urlparse(url)
    if p.scheme != "https" or not p.hostname:
        return False, "not an https URL"
    if not _public_host(p.hostname):
        return False, "host does not resolve to a public address"
    if post:
        req = urllib.request.Request(url, data=b"List-Unsubscribe=One-Click", method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA})
    else:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with _opener.open(req, timeout=25) as r:
            return 200 <= r.status < 300, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:160]


# ---------------------------------------------------------------- Microsoft 365

def _m365_app():
    import msal
    cache = msal.SerializableTokenCache()
    if TOKEN_FILE.exists():
        cache.deserialize(TOKEN_FILE.read_text(encoding="utf-8"))
    app = msal.PublicClientApplication(M365_CLIENT_ID, authority=f"https://login.microsoftonline.com/{M365_TENANT_ID}",
                                       token_cache=cache)
    return app, cache


def _m365_save(cache) -> None:
    if cache.has_state_changed:
        _write_private(TOKEN_FILE, cache.serialize())


def _m365_token() -> tuple[str | None, str | None]:
    app, cache = _m365_app()
    accts = app.get_accounts()
    if not accts:
        return None, "Not signed in. Call lethe_login, then lethe_login_finish."
    res = app.acquire_token_silent(M365_SCOPES, account=accts[0])
    _m365_save(cache)
    if not res or "access_token" not in res:
        return None, "Sign-in expired. Call lethe_login, then lethe_login_finish."
    return res["access_token"], None


def _m365_messages(since: dt.datetime):
    tok, err = _m365_token()
    if err:
        raise RuntimeError(err)
    g = "https://graph.microsoft.com/v1.0/me"
    skip = set()
    for wk in ("sentitems", "drafts", "outbox"):
        try:
            skip.add(_http_json(f"{g}/mailFolders/{wk}?$select=id", tok)["id"])
        except Exception:
            pass
    q = urllib.parse.urlencode({
        "$filter": f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "$select": "from,receivedDateTime,parentFolderId,internetMessageHeaders",
        "$top": "200",
    })
    url = f"{g}/messages?{q}"
    while url:
        d = _http_json(url, tok)
        for m in d.get("value", []):
            if m.get("parentFolderId") in skip:
                continue
            ea = (m.get("from") or {}).get("emailAddress") or {}
            hdr = {h["name"].lower(): h["value"] for h in (m.get("internetMessageHeaders") or [])}
            yield dict(addr=(ea.get("address") or "").lower(), name=ea.get("name") or "",
                       when=m.get("receivedDateTime") or "", lu=hdr.get("list-unsubscribe", ""),
                       lup=hdr.get("list-unsubscribe-post", ""), lid=hdr.get("list-id", ""))
        url = d.get("@odata.nextLink")


# ---------------------------------------------------------------- Gmail

def _gmail_creds():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    if not TOKEN_FILE.exists():
        return None, "Not signed in. Run `lethe-mcp auth` in a terminal, or call lethe_login."
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), GMAIL_SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            _write_private(TOKEN_FILE, creds.to_json())
        else:
            return None, "Sign-in expired. Run `lethe-mcp auth` or call lethe_login."
    return creds, None


def _gmail_login(timeout: int = 240) -> str:
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(GMAIL_SECRETS, GMAIL_SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True, timeout_seconds=timeout,
                                  authorization_prompt_message="lethe: opening your browser to sign in to Google: {url}",
                                  success_message="lethe is signed in. You can close this tab.",
                                  prompt="consent")
    _write_private(TOKEN_FILE, creds.to_json())
    return "Signed in to Gmail (scope gmail.metadata: headers only, no message bodies)."


def _gmail_messages(since: dt.datetime):
    creds, err = _gmail_creds()
    if err:
        raise RuntimeError(err)
    base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    cutoff_ms = int(since.timestamp() * 1000)
    hdrs = "&".join(f"metadataHeaders={h}" for h in ("From", "List-Unsubscribe", "List-Unsubscribe-Post", "List-Id"))

    def get(mid):
        return _http_json(f"{base}/{mid}?format=metadata&{hdrs}", creds.token)

    page = None
    with cf.ThreadPoolExecutor(4) as ex:
        while True:
            # gmail.metadata does not allow the q= search parameter, so page newest-first and stop at the cutoff
            url = f"{base}?maxResults=500&includeSpamTrash=true" + (f"&pageToken={page}" if page else "")
            d = _http_json(url, creds.token)
            ids = [m["id"] for m in d.get("messages", [])]
            done = False
            # The list is newest-first. Fetch headers in small chunks and stop at the first
            # chunk that is entirely older than the cutoff, so a short window stays cheap.
            for i in range(0, len(ids), 20):
                older = 0
                chunk = list(ex.map(get, ids[i:i + 20]))
                for m in chunk:
                    if int(m.get("internalDate", 0)) < cutoff_ms:
                        older += 1
                        continue
                    if {"SENT", "DRAFT"} & set(m.get("labelIds", [])):
                        continue
                    h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
                    frm = h.get("from", "")
                    am = re.search(r"<([^>]+)>", frm)
                    addr = (am.group(1) if am else frm).strip().lower()
                    name = frm.split("<")[0].strip().strip('"') if am else ""
                    when = dt.datetime.fromtimestamp(int(m["internalDate"]) / 1000, dt.timezone.utc).isoformat()
                    yield dict(addr=addr, name=name, when=when, lu=h.get("list-unsubscribe", ""),
                               lup=h.get("list-unsubscribe-post", ""), lid=h.get("list-id", ""))
                if chunk and older == len(chunk):
                    done = True
                    break
            page = d.get("nextPageToken")
            if done or not page:
                break
            if creds.expired:
                creds, _ = _gmail_creds()


# ---------------------------------------------------------------- scans

def _scan_path(scan_id: str | None) -> Path | None:
    if scan_id:
        p = SCANS / f"{scan_id}.json"
        return p if p.exists() else None
    files = sorted(SCANS.glob("*.json"))
    return files[-1] if files else None


def _load_scan(scan_id: str | None):
    p = _scan_path(scan_id)
    if not p:
        return None, "No scan found. Run lethe_scan first."
    return json.loads(p.read_text(encoding="utf-8")), None


def _short(url: str, n: int = 120) -> str:
    return url if len(url) <= n else url[:n] + "…"


def _sender_line(s: dict) -> dict:
    return {k: s[k] for k in ("addr", "name", "count", "last", "method", "flags", "status")}


# ---------------------------------------------------------------- manual unsubscribe list

def _manual_load() -> dict[str, dict]:
    """Entries keyed by sender address. A scan groups mail by sender, so there is one entry per sender."""
    if not MANUAL_FILE.exists():
        return {}
    return json.loads(MANUAL_FILE.read_text(encoding="utf-8"))


def _manual_save(entries: dict[str, dict]) -> None:
    tmp = MANUAL_FILE.with_name(MANUAL_FILE.name + ".tmp")
    _write_private(tmp, json.dumps(entries, ensure_ascii=False, indent=1))
    os.replace(tmp, MANUAL_FILE)


def _manual_record(found: list[dict]) -> int:
    """Add senders that need a manual unsubscribe; return how many are new. A sender already on the
    list keeps its first_seen and done state, and gets the newest link (tokens expire)."""
    if not found:
        return 0
    entries = _manual_load()
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    new = 0
    for f in found:
        cur = entries.get(f["addr"])
        if cur is None:
            new += 1
            cur = entries[f["addr"]] = dict(addr=f["addr"], first_seen=today, done=False, done_at=None)
        cur.update(name=f["name"], list_id=f["list_id"] or cur.get("list_id", ""), url=f["url"],
                   reason=f["reason"], flags=f["flags"])
    _manual_save(entries)
    return new


# ---------------------------------------------------------------- decisions

DECISION_STATES = ("keep", "unsubscribed", "junk", "rule", "leave")


def _list_targets(r: dict, allow_link_visits: bool) -> list[dict]:
    """The unsubscribe requests to make for one sender: one per list it runs. Scans made before
    lists were tracked fall back to the sender's newest header."""
    lists = r.get("lists") or [dict(list_id=r.get("list_id") or r["addr"], name=r.get("name", ""),
                                    method=r["method"], url=(r["targets"]["https"] or [""])[0])]
    return [l for l in lists if (l.get("url") or "").lower().startswith("https://")
            and (l["method"] == "one-click" or (l["method"] == "link" and allow_link_visits))]


def _decisions_load() -> dict[str, dict]:
    """Every sender you have decided on, keyed by address: status (keep, unsubscribed, junk, rule,
    leave), the date decided, and the sender's name."""
    if not DECISIONS_FILE.exists():
        return {}
    return json.loads(DECISIONS_FILE.read_text(encoding="utf-8"))


def _decisions_save(entries: dict[str, dict]) -> None:
    tmp = DECISIONS_FILE.with_name(DECISIONS_FILE.name + ".tmp")
    _write_private(tmp, json.dumps(entries, ensure_ascii=False, indent=1))
    os.replace(tmp, DECISIONS_FILE)


def _decide_many(items: list[tuple[str, str, str]]) -> None:
    """Record (addr, status, name) decisions, dated today. A newer decision replaces an older one."""
    if not items:
        return
    _home()
    entries = _decisions_load()
    today = dt.date.today().isoformat()
    for addr, status, name in items:
        e = entries.get(addr, {})
        e.update(status=status, since=today)
        if name and not e.get("name"):
            e["name"] = name
        entries[addr] = e
    _decisions_save(entries)


def _decide(addr: str, status: str, name: str = "") -> None:
    _decide_many([(addr, status, name)])


# ---------------------------------------------------------------- review page

REVIEW_ACTIONS = {"KEEP": "keep", "UNSUB": "unsub", "UNSUB-ALL-LISTS": "unsub", "RESEND": "unsub",
                  "JUNK": "junk", "RULE-DELETE": "rule", "WAIT": "wait", "LEAVE": "leave"}


def parse_review_text(text: str) -> dict[str, list[str]]:
    """Read the text the review page's Copy decisions button makes:
    a heading per action ("UNSUB (8):"), then one sender per line. A line may carry a mailbox
    label before the address ("800PG a@b.com"); the address is the last word."""
    out: dict[str, list[str]] = {}
    cur = None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^([A-Z][A-Z-]*)\s*\(\d+\)\s*:?$", line)
        if m:
            cur = REVIEW_ACTIONS.get(m.group(1))
            continue
        addr = line.split()[-1].strip("<>,;").lower()
        if cur and "@" in addr and addr not in out.setdefault(cur, []):
            out[cur].append(addr)
    return out


def _review_data(scan: dict, decisions: dict[str, dict]) -> dict:
    """Sort a scan's senders into the review page's sections."""
    try:
        scan_day = dt.datetime.strptime(scan["scan_id"][:8], "%Y%m%d").date()
    except ValueError:
        scan_day = dt.date.today()
    quiet_before = (scan_day - dt.timedelta(days=7)).isoformat()
    flagged, new, still, quiet, nohdr = [], [], [], [], []
    for r in scan["senders"]:
        base = dict(addr=r["addr"], name=r.get("name") or r["addr"], count=r["count"], last=r["last"],
                    method=r.get("method"), lists=len(r.get("lists") or []))
        d = decisions.get(r["addr"])
        if d:
            if d.get("status") == "unsubscribed" and r["last"] > d.get("since", ""):
                (quiet if r["last"] < quiet_before else still).append(dict(base, since=d["since"]))
            continue
        if r.get("method"):
            if r.get("flags"):
                flagged.append(dict(base, why="; ".join(r["flags"])))
            else:
                new.append(base)
        elif r["count"] >= 3:
            nohdr.append(base)
    return dict(scan_id=scan["scan_id"], scan_day=scan_day.isoformat(), provider=scan.get("provider", PROVIDER),
                days=scan.get("days"), messages=scan.get("messages", 0), senders=len(scan["senders"]),
                list_senders=sum(1 for r in scan["senders"] if r.get("method")),
                kept=sum(1 for d in decisions.values() if d.get("status") == "keep"),
                flagged=flagged, new=new, still=still, quiet=quiet, nohdr=nohdr[:40])


def _render_review(data: dict) -> str:
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (REVIEW_TEMPLATE.replace("__TITLE__", html.escape(f"lethe review — {data['scan_day']}"))
            .replace("__DATA__", blob))


REVIEW_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#f6f4ef;--card:#fff;--ink:#1d1d1b;--mute:#6b6a65;--line:#e4e1d8;--keep:#2f7d4f;--cut:#b4532a;--junk:#8a2b2b;--wait:#5a6b85;--acc:#1d1d1b}
@media (prefers-color-scheme:dark){:root{--bg:#141412;--card:#1d1d1a;--ink:#ecebe6;--mute:#9b998f;--line:#2e2d29;--acc:#ecebe6}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif}
main{max-width:760px;margin:0 auto;padding:20px 14px 120px}
h1{font-size:22px;margin:4px 0 2px;letter-spacing:-.01em}
.sub{color:var(--mute);font-size:13px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:16px 0 8px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}
.stat b{display:block;font-size:20px}
.stat span{font-size:12px;color:var(--mute)}
h2{font-size:15px;margin:26px 0 4px;text-transform:uppercase;letter-spacing:.05em}
.note{color:var(--mute);font-size:13px;margin:0 0 10px}
.empty{color:var(--mute);font-size:13px;font-style:italic;margin:4px 0}
.row{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin:6px 0;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.who{flex:1 1 240px;min-width:0}
.who .n{font-weight:600}
.who .a{color:var(--mute);font-size:12px;word-break:break-all}
.meta{font-size:12px;color:var(--mute)}
.late{color:var(--cut);font-weight:600}
.seg{display:flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{border:0;background:transparent;color:var(--mute);padding:7px 10px;font:inherit;font-size:13px;cursor:pointer}
.seg button+button{border-left:1px solid var(--line)}
.seg button.on[data-v=keep]{background:var(--keep);color:#fff}
.seg button.on[data-v=unsub],.seg button.on[data-v=resend],.seg button.on[data-v=rule]{background:var(--cut);color:#fff}
.seg button.on[data-v=junk]{background:var(--junk);color:#fff}
.seg button.on[data-v=wait],.seg button.on[data-v=skip]{background:var(--wait);color:#fff}
.bar{position:fixed;left:0;right:0;bottom:0;background:var(--card);border-top:1px solid var(--line);padding:10px 14px;display:flex;gap:10px;align-items:center;justify-content:center}
.bar button{background:var(--acc);color:var(--bg);border:0;border-radius:8px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer}
.bar .sum{font-size:13px;color:var(--mute)}
#out{display:none;width:100%;height:220px;margin-top:16px;font:12px ui-monospace,Menlo,monospace;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink);padding:8px}
details{margin:6px 0}
summary{cursor:pointer;color:var(--mute);font-size:13px}
@media (max-width:520px){.stats{grid-template-columns:repeat(2,1fr)}}
</style>
</head>
<body>
<main>
<h1 id="title"></h1>
<div class="sub" id="sub"></div>
<div class="stats">
 <div class="stat"><b id="sMsg"></b><span id="sMsgL"></span></div>
 <div class="stat"><b id="sList"></b><span>senders with an unsubscribe header</span></div>
 <div class="stat"><b id="sNew"></b><span>need a decision</span></div>
 <div class="stat"><b id="sStill"></b><span>still mailing after unsubscribe</span></div>
</div>

<h2>Looks like phishing</h2>
<p class="note">The sender or its display name looks wrong. Unsubscribing would only tell them your address is live. Junk them in your mail app instead.</p>
<div id="flag"></div>

<h2>New senders</h2>
<p class="note">Mailing lists you have not decided on yet. Each is set to Unsubscribe; flip the ones you want to keep.</p>
<div id="new"></div>

<h2>Still mailing after unsubscribe</h2>
<p class="note">Senders have 10 business days to stop. Before the deadline, mail still arriving isn't a failure; after it, re-send the unsubscribe.</p>
<div id="still"></div>
<details><summary id="quietSum"></summary><div id="quiet"></div></details>

<h2>No unsubscribe header</h2>
<p class="note">Frequent senders with nothing to unsubscribe through. An inbox rule in your mail app can send their mail straight to Deleted Items; lethe can't create one, so picks here come back as a to-do.</p>
<details><summary id="nohdrSum"></summary><div id="nohdr"></div></details>
<textarea id="out" readonly></textarea>
</main>

<div class="bar"><span class="sum" id="sum"></span><button id="copy">Copy decisions</button></div>

<script>
const D=__DATA__;
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const day=s=>new Date(s+'T12:00:00');
const fmt=d=>d.toLocaleDateString('en-US',{month:'short',day:'numeric'});
function bizEnd(since){let d=day(since),n=0;while(n<10){d.setDate(d.getDate()+1);const w=d.getDay();if(w&&w<6)n++}return d}
const KEY='lethe-review-'+D.scan_id;
let S={};try{S=JSON.parse(localStorage.getItem(KEY)||'{}')}catch(e){}
function save(){try{localStorage.setItem(KEY,JSON.stringify(S))}catch(e){}}

$('title').textContent='Mail review: '+fmt(day(D.scan_day));
$('sub').innerHTML=`lethe · ${D.provider==='gmail'?'Gmail':'Microsoft 365'} · last ${D.days} days · scan ${esc(D.scan_id)}. Nothing changes until you tap <b>Copy decisions</b> and paste the result back to your assistant.`;
$('sMsg').textContent=D.messages.toLocaleString();$('sMsgL').textContent=`messages · ${D.senders.toLocaleString()} senders`;
$('sList').textContent=D.list_senders.toLocaleString();
$('sNew').textContent=D.new.length+D.flagged.length;$('sStill').textContent=D.still.length;

function row(host,sec,it,opts,def,meta){
 const id=sec+'|'+it.addr; if(!(id in S))S[id]=def;
 const el=document.createElement('div');el.className='row';
 el.innerHTML=`<div class="who"><div class="n">${esc(it.name)}</div><div class="a">${esc(it.addr)}</div><div class="meta">${meta}</div></div><div class="seg">${opts.map(([v,l])=>`<button data-v="${v}">${l}</button>`).join('')}</div>`;
 const bs=el.querySelectorAll('button');const paint=()=>bs.forEach(b=>b.classList.toggle('on',b.dataset.v===S[id]));
 bs.forEach(b=>b.onclick=()=>{S[id]=b.dataset.v;save();paint();tally()});paint();host.appendChild(el);
}
function empty(host,t){host.innerHTML=`<p class="empty">${t}</p>`}
const lists=it=>it.lists>1?` · <b>${it.lists} lists</b>`:'';

D.flagged.length?D.flagged.forEach(it=>row($('flag'),'flag',it,[['junk','Junk'],['skip','Leave']],'junk',
 `${esc(it.why)} · ${it.count} msg · last ${it.last.slice(5)}`)):empty($('flag'),'Nothing suspicious.');
D.new.length?D.new.forEach(it=>row($('new'),'new',it,[['keep','Keep'],['unsub','Unsubscribe'],['junk','Junk']],'unsub',
 `${it.count} msg · last ${it.last.slice(5)} · ${it.method}${lists(it)}`)):empty($('new'),'No new senders.');
const today=day(D.scan_day);
D.still.length?D.still.forEach(it=>{const end=bizEnd(it.since),late=end<today;
 row($('still'),'still',it,[['wait','Wait'],['resend',it.lists>1?`Re-send all ${it.lists}`:'Re-send now'],['keep','Keep']],late?'resend':'wait',
 `${it.count} in ${D.days} days · last ${it.last.slice(5)} · unsubscribed ${it.since.slice(5)} · `+(late?`<span class="late">deadline ${fmt(end)} passed</span>`:`deadline ${fmt(end)}`)+lists(it))}):empty($('still'),'Everyone you unsubscribed from has stopped.');
$('quietSum').textContent=`Quiet for a week or more, so they look stopped (${D.quiet.length})`;
D.quiet.forEach(it=>row($('quiet'),'quiet',it,[['wait','Done'],['resend','Re-send']],'wait',`${it.count} in ${D.days} days · last ${it.last.slice(5)} · unsubscribed ${it.since.slice(5)}`));
$('nohdrSum').textContent=`Senders with 3 or more messages and no header (${D.nohdr.length})`;
D.nohdr.forEach(it=>row($('nohdr'),'rule',it,[['skip','Leave'],['rule','Rule → Delete']],'skip',`${it.count} msg · last ${it.last.slice(5)}`));

function tally(){const c={};Object.values(S).forEach(v=>{c[v]=(c[v]||0)+1});
 $('sum').textContent=`Keep ${c.keep||0} · Unsub ${c.unsub||0} · Re-send ${c.resend||0} · Junk ${c.junk||0} · Rules ${c.rule||0}`}
tally();save();
const LBL={keep:'KEEP',unsub:'UNSUB',junk:'JUNK',resend:'RESEND',rule:'RULE-DELETE',wait:'WAIT',skip:'LEAVE'};
$('copy').onclick=()=>{const g={};Object.entries(S).forEach(([k,v])=>{const addr=k.slice(k.indexOf('|')+1);(g[LBL[v]]=g[LBL[v]]||[]).push(addr)});
 const txt=`lethe review ${D.scan_id} decisions\n`+Object.entries(g).map(([k,a])=>`${k} (${a.length}):\n`+a.join('\n')).join('\n\n');
 const show=()=>{const o=$('out');o.style.display='block';o.value=txt;o.focus();o.select();$('copy').textContent='Select and copy below'};
 const done=()=>{$('copy').textContent='Copied ✓';setTimeout(()=>$('copy').textContent='Copy decisions',1500)};
 if(navigator.clipboard)navigator.clipboard.writeText(txt).then(done,show);else show()};
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- tools

@mcp.tool()
def lethe_auth_status() -> dict:
    """Report the provider, whether lethe is signed in, its scope, and whether the kill switch is on."""
    err = _check_provider()
    out = {"provider": PROVIDER or None, "home": str(HOME), "disabled": _disabled(), "version": __version__}
    if err:
        out["error"] = err
        return out
    if PROVIDER == "m365":
        app, _ = _m365_app()
        accts = app.get_accounts()
        out["signed_in_as"] = accts[0].get("username") if accts else None
        out["scope"] = M365_SCOPES
    else:
        creds, e = _gmail_creds()
        out["signed_in"] = creds is not None
        out["scope"] = GMAIL_SCOPES
        if e:
            out["note"] = e
    out["can_send_mail"] = False
    out["can_modify_mail"] = False
    return out


@mcp.tool()
def lethe_login() -> str:
    """Start sign-in. Microsoft 365: returns a URL and code to enter, then call lethe_login_finish.
    Gmail: opens a browser on this machine and waits up to four minutes for you to approve."""
    if err := _check_provider():
        return err
    if PROVIDER == "gmail":
        return _gmail_login()
    app, _ = _m365_app()
    flow = app.initiate_device_flow(scopes=M365_SCOPES)
    if "user_code" not in flow:
        return f"Could not start sign-in: {flow.get('error_description', flow)}"
    _write_private(FLOW_FILE, json.dumps(flow))
    return (f"Go to {flow['verification_uri']} and enter code {flow['user_code']}. "
            "Then call lethe_login_finish.")


@mcp.tool()
def lethe_login_finish() -> str:
    """Microsoft 365 only: complete the sign-in started by lethe_login. Safe to call repeatedly."""
    if PROVIDER != "m365":
        return "lethe_login_finish is only used with Microsoft 365."
    if not FLOW_FILE.exists():
        return "No sign-in in progress. Call lethe_login first."
    flow = json.loads(FLOW_FILE.read_text(encoding="utf-8"))
    flow["expires_at"] = min(flow.get("expires_at", time.time() + 60), time.time() + 60)
    app, cache = _m365_app()
    res = app.acquire_token_by_device_flow(flow)
    _m365_save(cache)
    if "access_token" in res:
        FLOW_FILE.unlink(missing_ok=True)
        _audit("login", provider="m365")
        return "Signed in (scope Mail.Read: lethe can read mail, and cannot send, move or delete it)."
    if res.get("error") in ("authorization_pending", "expired_token") and time.time() < json.loads(FLOW_FILE.read_text())["expires_at"]:
        return "Code not entered yet. Enter it, then call lethe_login_finish again."
    return f"Sign-in did not complete: {res.get('error_description') or res.get('error')}"


@mcp.tool()
def lethe_scan(days: int = 90, top: int = 25) -> dict:
    """Read the From and List-Unsubscribe headers of every message received in the last `days`
    days (all folders except Sent, Drafts and Outbox), group them by sender, and save the result.
    Returns totals, the scan_id, and the `top` biggest senders that can be unsubscribed from.
    A large mailbox can take a few minutes."""
    if err := _check_provider():
        return {"error": err}
    _home()
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(1, min(days, 3650)))
    gen = _m365_messages(since) if PROVIDER == "m365" else _gmail_messages(since)
    senders: dict[str, dict] = {}
    total = 0
    try:
        for m in gen:
            total += 1
            s = senders.setdefault(m["addr"], dict(addr=m["addr"], names=set(), count=0, last="", lu="", lup="", lid="",
                                                     lists={}))
            s["count"] += 1
            if m["name"]:
                s["names"].add(m["name"])
            if m["lu"]:
                # One sender can run several lists (TLDR sends a dozen newsletters from one address),
                # each with its own unsubscribe link. Keep the newest header for every list.
                key = parse_list_id(m["lid"]) or m["name"] or m["addr"]
                cur = s["lists"].get(key)
                if cur is None or m["when"] >= cur["when"]:
                    s["lists"][key] = dict(when=m["when"], name=m["name"], lu=m["lu"], lup=m["lup"])
            if m["when"] >= s["last"]:
                s["last"] = m["when"]
                if m["lu"]:  # keep the NEWEST header: unsubscribe tokens can expire
                    s["lu"], s["lup"], s["lid"] = m["lu"], m["lup"], m["lid"]
            elif m["lu"] and not s["lu"]:
                s["lu"], s["lup"], s["lid"] = m["lu"], m["lup"], m["lid"]
    except Exception as e:  # noqa: BLE001
        return {"error": f"scan failed after {total} messages: {e}"}
    rows = []
    for s in senders.values():
        targets = parse_list_unsubscribe(s["lu"])
        method = ("one-click" if targets["https"] and is_one_click(s["lup"]) else
                  "link" if targets["https"] else "mailto" if targets["mailto"] else None)
        names = sorted(s["names"])
        lists = []
        for key, l in sorted(s["lists"].items(), key=lambda kv: kv[1]["when"], reverse=True):
            t = parse_list_unsubscribe(l["lu"])
            lm = ("one-click" if t["https"] and is_one_click(l["lup"]) else
                  "link" if t["https"] else "mailto" if t["mailto"] else None)
            if lm:
                lists.append(dict(list_id=key, name=l["name"], last=l["when"][:10], method=lm,
                                  url=(t["https"] or t["mailto"])[0]))
        rows.append(dict(addr=s["addr"], name=names[0] if names else "", names=names, count=s["count"],
                         last=s["last"][:10], method=method, targets=targets, lu_raw=s["lu"][:2000], list_id=parse_list_id(s["lid"]),
                         lists=lists, flags=flags_for(s["addr"], names, s["lu"]) if method else [], status=None))
    rows.sort(key=lambda r: -r["count"])
    scan_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    scan = dict(scan_id=scan_id, provider=PROVIDER, days=days, since=since.isoformat(timespec="seconds"),
                messages=total, senders=rows)
    _write_private(SCANS / f"{scan_id}.json", json.dumps(scan, ensure_ascii=False))
    _audit("scan", scan_id=scan_id, messages=total, senders=len(rows))
    # Link-only senders need a click-through or login that lethe cannot do. Flagged senders are left
    # off: their links are the ones not to touch.
    manual_new = _manual_record([
        dict(addr=r["addr"], name=r["name"], list_id=r["list_id"], url=r["targets"]["https"][0],
             reason="only a web link: needs a click-through or login", flags=r["flags"])
        for r in rows if r["method"] == "link" and not r["flags"]])
    listy = [r for r in rows if r["method"]]
    c = Counter(r["method"] for r in listy)
    return dict(scan_id=scan_id, messages=total, senders=len(rows), list_senders=len(listy),
                list_messages=sum(r["count"] for r in listy), by_method=dict(c),
                flagged=sum(1 for r in listy if r["flags"]),
                manual_new=manual_new,
                top=[_sender_line(r) for r in listy[:top]],
                next="Page through with lethe_senders; unsubscribe with lethe_unsubscribe(senders=[...], confirm=true). "
                     "Senders that need a manual unsubscribe are kept by lethe_manual_list.")


@mcp.tool()
def lethe_senders(scan_id: str | None = None, query: str = "", method: str = "",
                  include_non_list: bool = False, limit: int = 50, offset: int = 0) -> dict:
    """Page through a saved scan (latest by default), biggest senders first.
    query filters on address or display name; method filters on one-click | link | mailto;
    include_non_list also shows senders with no List-Unsubscribe header."""
    scan, err = _load_scan(scan_id)
    if err:
        return {"error": err}
    q = query.lower().strip()
    rows = [r for r in scan["senders"]
            if (include_non_list or r["method"])
            and (not method or r["method"] == method)
            and (not q or q in r["addr"] or any(q in n.lower() for n in r["names"]))]
    page = rows[offset: offset + max(1, min(limit, 500))]
    return dict(scan_id=scan["scan_id"], matched=len(rows), offset=offset,
                senders=[_sender_line(r) for r in page],
                more=offset + len(page) < len(rows))


@mcp.tool()
def lethe_unsubscribe(senders: list[str], confirm: bool = False, scan_id: str | None = None,
                      allow_link_visits: bool = False, include_flagged: bool = False) -> dict:
    """Unsubscribe from the named sender addresses (from a saved scan; latest by default).

    One-click senders (RFC 8058) get a single POST to their own unsubscribe URL. Senders with
    only a plain link are skipped unless allow_link_visits=true; a visited link may still need a
    confirm click on the sender's page. mailto-only senders are never contacted: lethe cannot
    send mail, so their addresses are returned for you to email yourself. Flagged senders
    (possible phishing or broken headers) are skipped unless include_flagged=true.

    Nothing happens without confirm=true. Without it, this returns the plan."""
    if _disabled():
        return {"error": "lethe is disabled (kill switch)."}
    scan, err = _load_scan(scan_id)
    if err:
        return {"error": err}
    if isinstance(senders, str):
        senders = [senders]
    want = {s.strip().lower() for s in senders if s and s.strip()}
    idx = {r["addr"]: r for r in scan["senders"]}
    plan, skipped = [], []
    for a in sorted(want):
        r = idx.get(a)
        if not r:
            skipped.append(dict(addr=a, reason="not in scan"))
        elif not r["method"]:
            skipped.append(dict(addr=a, reason="no List-Unsubscribe header"))
        elif r["flags"] and not include_flagged:
            skipped.append(dict(addr=a, reason="flagged: " + "; ".join(r["flags"])))
        elif r["method"] == "mailto":
            skipped.append(dict(addr=a, reason="mailto only: send this yourself", mailto=r["targets"]["mailto"][0]))
        elif r["method"] == "link" and not allow_link_visits:
            skipped.append(dict(addr=a, reason="plain link only: pass allow_link_visits=true",
                                url=_short(r["targets"]["https"][0])))
        else:
            plan.append(r)
    if not confirm:
        return dict(dry_run=True, would_unsubscribe=[dict(addr=r["addr"], method=r["method"]) for r in plan],
                    skipped=skipped, next="Call again with confirm=true to act.")

    def act(r):
        # Every list the sender runs, not just the newest one.
        targets = _list_targets(r, allow_link_visits)
        outcomes = [(l, *_request(l["url"], post=(l["method"] == "one-click"))) for l in targets]
        ok = [o for o in outcomes if o[1]]
        detail = "; ".join(f"{l['list_id']}: {d}" for l, _, d in outcomes)[:500]
        if not ok:
            status = f"failed: {outcomes[0][2] if outcomes else 'no usable link'}"
        elif len(ok) < len(outcomes):
            status = f"partial: {len(ok)} of {len(outcomes)} lists"
        elif all(l["method"] == "one-click" for l, _, _ in outcomes):
            status = "unsubscribed"
        else:
            status = "link visited (may need a confirm click)"
        if len(outcomes) > 1 and status == "unsubscribed":
            status = f"unsubscribed ({len(outcomes)} lists)"
        return r["addr"], r["method"], status, detail

    results = []
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for addr, method, status, detail in ex.map(act, plan):
            idx[addr]["status"] = status
            results.append(dict(addr=addr, method=method, status=status))
            _audit("unsubscribe", scan_id=scan["scan_id"], addr=addr, method=method, status=status, detail=detail)
            if not status.startswith("failed"):
                _decide(addr, "unsubscribed", idx[addr]["name"])
    _write_private(SCANS / f"{scan['scan_id']}.json", json.dumps(scan, ensure_ascii=False))
    manual_new = _manual_record([
        dict(addr=r["addr"], name=r["name"], list_id=r.get("list_id", ""), url=r["targets"]["https"][0],
             reason=f"automatic unsubscribe failed: {idx[r['addr']]['status'][len('failed: '):]}", flags=r["flags"])
        for r in plan if idx[r["addr"]]["status"].startswith("failed")])
    c = Counter("ok" if r["status"].startswith("unsubscribed") else "visited" if r["status"].startswith("link")
                else "partial" if r["status"].startswith("partial") else "failed" for r in results)
    return dict(scan_id=scan["scan_id"], summary=dict(c), results=results, skipped=skipped,
                manual_new=manual_new,
                note="Senders may take up to 10 days to stop. Existing mail is not touched.")


@mcp.tool()
def lethe_manual_list(include_done: bool = False, query: str = "", limit: int = 50, offset: int = 0) -> dict:
    """Senders that lethe could not unsubscribe from automatically and you must do by hand: their
    only unsubscribe route is a web page (a click-through or login), or the automatic request failed.
    Each has the sender, list ID, link, reason and the date first seen. Pending entries by default;
    include_done=true also shows the ones marked done. query filters on address, name or list ID.
    Mark entries finished with lethe_manual_done."""
    entries = _manual_load()
    q = query.lower().strip()
    rows = sorted((e for e in entries.values()
                   if (include_done or not e["done"])
                   and (not q or q in e["addr"] or q in e["name"].lower() or q in e["list_id"].lower())),
                  key=lambda e: (e["done"], e["first_seen"], e["addr"]))
    page = rows[offset: offset + max(1, min(limit, 500))]
    return dict(pending=sum(1 for e in entries.values() if not e["done"]),
                done=sum(1 for e in entries.values() if e["done"]),
                matched=len(rows), offset=offset, entries=page, more=offset + len(page) < len(rows))


@mcp.tool()
def lethe_manual_done(senders: list[str], done: bool = True) -> dict:
    """Mark the named sender addresses on the manual unsubscribe list as done (you unsubscribed by
    hand). Pass done=false to put them back. Nothing is sent anywhere."""
    if isinstance(senders, str):
        senders = [senders]
    want = sorted({s.strip().lower() for s in senders if s and s.strip()})
    entries = _manual_load()
    now = dt.datetime.now(dt.timezone.utc).date().isoformat()
    updated = [a for a in want if a in entries]
    for a in updated:
        entries[a]["done"] = done
        entries[a]["done_at"] = now if done else None
        _audit("manual_done" if done else "manual_reopen", addr=a)
    if updated:
        _manual_save(entries)
    return dict(updated=updated, not_found=[a for a in want if a not in entries],
                pending=sum(1 for e in entries.values() if not e["done"]))


@mcp.tool()
def lethe_report(scan_id: str | None = None) -> dict:
    """What has been done for a scan: every sender with a recorded unsubscribe status."""
    scan, err = _load_scan(scan_id)
    if err:
        return {"error": err}
    done = [_sender_line(r) for r in scan["senders"] if r.get("status")]
    return dict(scan_id=scan["scan_id"], acted_on=len(done),
                summary=dict(Counter(r["status"].split(":")[0] for r in done)), senders=done)


@mcp.tool()
def lethe_review(scan_id: str | None = None, include_html: bool = False) -> dict:
    """Write the review page for a scan (latest by default): one HTML file that sorts senders into
    Looks like phishing, New senders, Still mailing after unsubscribe (with each sender's 10-business-day
    deadline), and No unsubscribe header. Every row has buttons; the page's Copy decisions button makes
    the text lethe_apply_review takes. Senders already decided (decisions.json) are not asked again.
    Returns the file path; include_html=true also returns the page itself, for publishing it somewhere
    the user can open it."""
    scan, err = _load_scan(scan_id)
    if err:
        return {"error": err}
    _home()
    data = _review_data(scan, _decisions_load())
    REVIEWS.mkdir(parents=True, exist_ok=True)
    path = REVIEWS / f"{scan['scan_id']}.html"
    page = _render_review(data)
    _write_private(path, page)
    _audit("review", scan_id=scan["scan_id"])
    out = dict(scan_id=scan["scan_id"], path=str(path),
               counts=dict(flagged=len(data["flagged"]), new=len(data["new"]), still_mailing=len(data["still"]),
                           quiet=len(data["quiet"]), no_header=len(data["nohdr"])),
               next="Open the page, pick an action per sender, tap Copy decisions, and pass the text to "
                    "lethe_apply_review (first without confirm to see the plan).")
    if include_html:
        out["html"] = page
    return out


@mcp.tool()
def lethe_apply_review(decisions: str, confirm: bool = False, scan_id: str | None = None,
                       allow_link_visits: bool = False) -> dict:
    """Carry out the text made by the review page's Copy decisions button.

    UNSUB, UNSUB-ALL-LISTS and RESEND senders are unsubscribed (every list each one runs), exactly as
    lethe_unsubscribe would. KEEP, JUNK, RULE-DELETE and LEAVE are remembered in decisions.json so the
    next review doesn't ask again. lethe cannot touch the mailbox, so JUNK and RULE-DELETE senders are
    returned as a to-do for the user's mail app. WAIT changes nothing.

    Nothing happens without confirm=true. Without it, this returns the plan."""
    picks = parse_review_text(decisions)
    if not picks:
        return {"error": "No decisions found. Pass the text from the review page's Copy decisions button."}
    unsub = picks.get("unsub", [])
    result = (lethe_unsubscribe(unsub, confirm=confirm, scan_id=scan_id, allow_link_visits=allow_link_visits)
              if unsub else None)
    remember = {k: picks.get(k, []) for k in ("keep", "junk", "rule", "leave")}
    if confirm:
        scan, _ = _load_scan(scan_id)
        names = {r["addr"]: r.get("name", "") for r in (scan or {}).get("senders", [])}
        _decide_many([(a, st, names.get(a, "")) for st, addrs in remember.items() for a in addrs])
        _audit("apply_review", **{k: len(v) for k, v in picks.items()})
    return dict(dry_run=not confirm, unsubscribe=result,
                remembered={k: len(v) for k, v in remember.items()},
                waiting=len(picks.get("wait", [])),
                for_your_mail_app=dict(junk=remember["junk"], rule_to_deleted_items=remember["rule"]),
                note=("Call again with confirm=true to act." if not confirm else
                      "lethe cannot move mail or create rules: junk and rule senders are listed for you to "
                      "handle in your mail app."))


# ---------------------------------------------------------------- entry points

def _cli_auth() -> int:
    if err := _check_provider():
        print(err, file=sys.stderr)
        return 2
    if PROVIDER == "gmail":
        print(_gmail_login())
        return 0
    print(lethe_login())
    input("Press Enter after you have approved the sign-in... ")
    for _ in range(5):
        msg = lethe_login_finish()
        print(msg)
        if msg.startswith("Signed in"):
            return 0
        time.sleep(3)
    return 1


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "auth":
        sys.exit(_cli_auth())
    if len(sys.argv) > 1 and sys.argv[1] in ("-V", "--version"):
        print(__version__)
        return
    mcp.run()


if __name__ == "__main__":
    main()
