# Security

## The guarantee

lethe cannot send, move, delete or relabel mail. This is not a check in lethe's code; it is the scope the token carries:

- **Microsoft 365:** `Mail.Read` only. Graph refuses every write with that token.
- **Gmail:** `gmail.metadata` only. Google refuses every write, and refuses to return message bodies at all.

Verify it yourself:

1. Your Entra app's **API permissions** page lists `Mail.Read` (plus the default `User.Read`) and nothing else. For Gmail, the consent screen lists only "View your email message metadata such as labels and headers".
2. `lethe_auth_status` reports the scope in use.
3. `grep -n "SCOPES =" server.py` shows the two scope constants; nothing else requests a token.

## Where the guarantee stops

**"Cannot change your mail" is narrower than "safe".** Be clear about the rest:

- **lethe makes outbound HTTP requests.** `lethe_unsubscribe` contacts the URL a sender put in its own header. That tells the sender your address is live and reachable. Do it only for senders you recognise. lethe skips senders its heuristics flag as possible phishing, but heuristics miss things.
- **`Mail.Read` can read every message body** in a Microsoft 365 mailbox. lethe only asks Graph for headers, but the token would permit more, and whatever an assistant reads can end up in the context of a model you do not control. There is no narrower Graph scope that exposes headers alone. Gmail's `gmail.metadata` does not have this problem.
- **The token file is a credential.** `LETHE_HOME/token.json` holds a refresh token. lethe writes it mode 600 in a mode-700 directory. Treat it like a password.
- **Saved scans contain sender addresses and unsubscribe URLs**, which often embed a per-recipient token. They live in `LETHE_HOME/scans/`, mode 600. The manual unsubscribe list (`LETHE_HOME/manual_unsubscribe.json`, mode 600) holds the same kind of URL.
- **The phishing flags, SSRF guard and confirm gate are code**, so a bug can bypass them. The scope is the only boundary Microsoft and Google enforce.

## Reporting

Open a private security advisory on the GitHub repository, or email the maintainer listed there.
