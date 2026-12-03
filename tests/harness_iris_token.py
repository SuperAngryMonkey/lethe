"""Dev-only harness: run lethe's M365 scan using the iris token cache (Mail.ReadWrite can read),
before lethe has its own Entra app. Usage: python harness_iris_token.py <days>"""
import json, os, sys, time
from pathlib import Path
os.environ["LETHE_PROVIDER"] = "m365"
os.environ["LETHE_M365_CLIENT_ID"] = "dev"
os.environ["LETHE_HOME"] = "/tmp/lethe-dev"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import msal, server
cache = msal.SerializableTokenCache()
cache.deserialize((Path.home() / "Projects/iris/.token_cache.json").read_text())
app = msal.PublicClientApplication("cf1473d7-9c86-4833-9d88-d9f91c120546",
      authority="https://login.microsoftonline.com/cc06d355-c099-4a61-8aae-61973e4eb27e", token_cache=cache)
tok = app.acquire_token_silent(["Mail.ReadWrite"], account=app.get_accounts()[0])["access_token"]
server._m365_token = lambda: (tok, None)
t = time.time()
r = server.lethe_scan(days=int(sys.argv[1]) if len(sys.argv) > 1 else 7, top=8)
print(json.dumps({k: v for k, v in r.items() if k != "top"}, indent=1))
for x in r.get("top", []): print(x["count"], x["method"], x["addr"], x["flags"])
print("secs", round(time.time() - t, 1))
p = server.lethe_unsubscribe(senders=["noreply@classicfirearms.com", "postal@btrzt.com", "mail@email.gobrightline.com", "nobody@nowhere.com"])
print(json.dumps(p, indent=1))
print(json.dumps(server.lethe_senders(query="tldr", limit=3), indent=1))
print(json.dumps(server.lethe_auth_status(), indent=1))
