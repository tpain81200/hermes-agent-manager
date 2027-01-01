# Security

**The password is the key to your computer account.** Agents can run commands, so whoever signs in can too. Publish the app only in a
private network or behind HTTPS, and pick a long password.

- Listens on this computer only, unless you change that. Unknown host names are refused (protects against DNS rebinding).
- Password: scrypt hash only. Sign-ins: SHA-256 of a random token only. Five wrong tries pause signing in, for longer each time.
- Browser: `HttpOnly`, `SameSite=Strict` cookie, `Secure` over HTTPS; every change needs the same origin and a custom header; a strict
  content security policy, no third-party code.
- Apps: `Authorization: Bearer`. A cookie sent along with it does not count. Each app can be signed out in Settings.
- Hermes: single-use tickets from its private local socket. No Hermes token is stored.
- Added servers: your server signs in to them and passes requests on. Browsers and apps never get those sign-ins; they are in
  `data/secrets/server_<id>.json` (mode 600), belong to one address, and are only ever sent there: `https://` only, no redirects followed.
  The agent named in a request alone decides which server gets it, and your server's own checks (host, origin, sign-in) come first. Only
  agent routes are passed on, never sign-in, password or server routes, and never a request that came from another server. Answers count as
  data: no web page of another server is delivered under your address. Whoever controls a server you add can show you what it likes in the
  names of its own agents, but not in those of others.
- Agent pictures: PNG, JPEG or WebP, recognised by content, 3 MB and 2048 x 2048 at most, drawn again before upload (no photo details).
- The Fish Audio key is in `data/secrets/fish_api_key` (mode 600). No route returns it.
- Updates: only for the signed-in owner, with the same origin checks as every change, and never for a request from another server. They come only
  from the git remote `origin` your copy was installed from; no address or version can be named in the request. Only a clean move forward is
  made, without running git hooks. So you trust whoever can write to that repository, as you did when you installed it.
- Known secret formats are masked in what is shown and spoken. That is a safety net, not a guarantee.
- Live calls cannot approve anything. Approvals and private requests need a tap, and speech that is nothing but approval words is marked as spoken.
- `ask-owner`: the secret goes to the waiting command, not to the chat, a log or the model. On Linux a file is handed over in memory
  (tmpfs); macOS has no such place, so there it is in your private temporary folder until it is read or expires.
- All agents run as the same user. The checks between them stop mistakes, not a hostile program running as you.

What leaves the computer: a look for updates at GitHub, without anything about you (docs/INSTALL.md, can be turned off); text spoken in calls and voice notes goes to Fish Audio when that voice is used; with an Apple push key, the title and a short preview of each notification go to Apple (docs/IOS-PUSH.md); whatever Hermes itself sends to its models and chat apps.
