# Connect the app to your server

The app asks for the address of your server and your password. After that it stays signed in. There are three ways to reach the server.

## Same network

The server only listens on its own computer until you change that. Put the address the computer has in your network into `ham.env`,
then `./ham restart`:

```
HAM_HOST=192.168.1.20
```

In the app: `http://192.168.1.20:9121`. This connection is not encrypted, and the app says so before it sends your password. Use it only in
a network you trust, and give the computer a fixed address in your router. The web app cannot use the microphone this way (browsers want
`https://`); the native app can.

## Tailscale (easiest from anywhere)

Install Tailscale on the server and on your phone, with the same account. On the server: `./ham tailscale`. In the app, the address it
prints: `https://my-machine.my-tailnet.ts.net`. It is encrypted and not reachable from the internet.

## Your own domain

Let your reverse proxy forward an HTTPS name to the server, with WebSockets, and add the name in Settings, Server. In the app:
`https://agents.example.com`.

### With a code in front of it

A proxy can ask for something else first, for example a code from an authenticator app (nginx `auth_request` and a small login page).
The app notices such a page, asks for the code itself, and sends the proxy's cookie with every request, voice stream and live
connection from then on. The cookie is kept in the secure storage of the device, belongs to that one server, and is never sent anywhere
else. When it runs out, the app asks for a new code and you stay signed in.

The same goes for a server you add in Settings, Servers: your own server fills in the page with the code you type. When the cookie runs
out, that server shows *sign in again*.

This works when the page

- is on the same name as the server, and requests without the cookie get a redirect to it (or the page itself),
- is a plain HTML form (`method="post"`) with one field to fill in; hidden fields are sent along,
- answers a right code with a cookie, without needing JavaScript.

Login pages with a user name and password, or on another name (Authelia, Cloudflare Access, ...), are not supported. Use Tailscale for
those, or let the proxy pass this server through and rely on its own password.

nginx, with the login page on port 8095:

```nginx
location / {
    auth_request /__gate/auth;
    error_page 401 = @login;
    proxy_pass http://127.0.0.1:9121;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $http_connection;
    proxy_read_timeout 1h;
}
location = /__gate/auth {
    internal;
    proxy_pass http://127.0.0.1:8095/auth;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
}
location /__gate/ { proxy_pass http://127.0.0.1:8095; proxy_set_header Host $host; }
location @login { return 302 /__gate/login; }
```

## When it does not connect

| The app says | Do |
|---|---|
| This address is not allowed yet | Add the name in Settings, Server (open them on the computer itself) |
| Could not reach the server | Is the server running (`./ham status`)? Is the phone in the same network, or Tailscale on? |
| Can't reach the server, with *Use another server* | The stored address no longer answers. The button signs out so that you can enter a new one |
| Asks for a code again and again | The page did not set a cookie, or the clock of the server or phone is wrong |
