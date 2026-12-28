# Security

**The password is the key to your computer account.** Agents can run commands, so whoever signs in can too. Publish the app only in a
private network or behind HTTPS, and pick a long password.

- Listens on this computer only, unless you change that. Unknown host names are refused (protects against DNS rebinding).
- Password: scrypt hash only. Sign-ins: SHA-256 of a random token only. Five wrong tries pause signing in, for longer each time.
- Browser: `HttpOnly`, `SameSite=Strict` cookie, `Secure` over HTTPS; every change needs the same origin and a custom header; a strict
  content security policy, no third-party code.
- Apps: `Authorization: Bearer`. A cookie sent along with it does not count. Each app can be signed out in Settings.
- Hermes: single-use tickets from its private local socket. No Hermes token is stored.
- The Fish Audio key is in `data/secrets/fish_api_key` (mode 600). No route returns it.
- Known secret formats are masked in what is shown and spoken. That is a safety net, not a guarantee.
- Live calls cannot approve anything. Approvals and private requests need a tap, and speech that is nothing but approval words is marked as spoken.
- `ask-owner`: the secret goes to the waiting command, not to the chat, a log or the model. On Linux a file is handed over in memory
  (tmpfs); macOS has no such place, so there it is in your private temporary folder until it is read or expires.
- All agents run as the same user. The checks between them stop mistakes, not a hostile program running as you.

What leaves the computer: text spoken in calls and voice notes goes to Fish Audio when that voice is used; whatever Hermes itself sends to its models and chat apps.
