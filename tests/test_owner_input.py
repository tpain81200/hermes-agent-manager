"""Owner input (ask-owner): broker + browser routes + the real helper script, end to end on a private socket.

Runs a throwaway broker in a temp dir (never the service's data/owner-input), the browser routes through aiohttp's
TestClient, and tools/ask-owner as a subprocess exactly as an agent would. Secret files go to a private dir on
/dev/shm. A canary secret is used throughout; at the end every captured log line, every helper output, every
browser-facing snapshot and a temp state.db holding the helper's output (what Hermes would save as the tool
result) are scanned and must not contain it.

Run: .venv/bin/python -m unittest tests.test_owner_input -v
"""
import asyncio
import io
import json
import logging
import os
import secrets
import shutil
import socket
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import config, owner_input, redact  # noqa: E402

HELPER = ROOT / "tools" / "ask-owner"
HDR = {"Host": "localhost:9122", "Origin": "http://localhost:9122", "X-HAM-Request": "1"}
PROFILES = ["juliet", "bravo", "tango", "delta"]
CANARY = "cAnArY-oi-" + secrets.token_hex(6) + "-Pw!"

LOG_BUF = io.StringIO()
_h = logging.StreamHandler(LOG_BUF)
_h.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
logging.getLogger().addHandler(_h)
logging.getLogger().setLevel(logging.DEBUG)
_h.addFilter(redact.SecretLogFilter())

SEEN_OUTPUT: list[str] = []      # everything the helper printed (stdout + stderr): what an agent transcript would hold
SEEN_SNAPSHOTS: list[str] = []   # everything broadcast to browsers / returned by GET


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp.test_utils import TestClient, TestServer
        from server import app as appmod
        self.tmp = Path(tempfile.mkdtemp(prefix="oi-test-"))
        self.shm = Path(tempfile.mkdtemp(prefix="oi-test-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None))
        self.secdir = self.shm / "ask-owner"
        self.base = self.tmp / "owner-input"
        self.fakehome = self.tmp / "hermes"
        for p in PROFILES + ["intruder"]:
            (self.fakehome / "profiles" / p).mkdir(parents=True)
        app = appmod.make_app(9122)
        signed_in = mock.patch.object(appmod.auth, "signed_in", lambda request: True)
        signed_in.start()
        self.addCleanup(signed_in.stop)
        app.on_startup.clear()
        app.on_cleanup.clear()

        async def notify(snap):
            SEEN_SNAPSHOTS.append(json.dumps(snap))
        self.broker = owner_input.Broker(base=self.base, profiles=PROFILES, notify=notify)
        app["owner_input"] = self.broker
        await self.broker.start()
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.broker.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.shm, ignore_errors=True)

    # ------------------------------------------------------------------ helpers
    def env(self, profile="juliet", **extra):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("ASK_OWNER", "HERMES_"))}
        e.update({"HERMES_HOME": str(self.fakehome / "profiles" / profile), "ASK_OWNER_DIR": str(self.base),
                  "ASK_OWNER_TMPDIR": str(self.secdir)})
        e.update(extra)
        return e

    async def run_helper(self, *args, profile="juliet", env=None):
        return await asyncio.create_subprocess_exec(str(HELPER), *args, env=env or self.env(profile),
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

    async def finish(self, proc, timeout=20):
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
        out, err = out.decode(), err.decode()
        SEEN_OUTPUT.extend([out, err])
        return proc.returncode, out, err

    async def listing(self):
        r = await self.client.get("/api/owner-input", headers={"Host": "localhost:9122"})
        text = await r.text()
        SEEN_SNAPSHOTS.append(text)
        return json.loads(text)

    async def wait_pending(self, n=1, profile=None):
        for _ in range(100):
            data = await self.listing()
            items = [r for r in data["pending"] if not profile or r["profile"] == profile]
            if len(items) >= n:
                return items
            await asyncio.sleep(0.05)
        self.fail("request never showed up")

    async def respond(self, body, headers=HDR):
        r = await self.client.post("/api/owner-input/respond", data=json.dumps(body),
                                   headers={**headers, "Content-Type": "application/json"})
        text = await r.text()
        SEEN_SNAPSHOTS.append(text)
        try:
            return r.status, json.loads(text)
        except ValueError:
            return r.status, {"raw": text}


class SecretFlow(Base):
    async def test_all_profiles_secret_lifecycle(self):
        for profile in PROFILES:
            proc = await self.run_helper("secret", "--label", f"SSH password ({profile})", "--purpose", "copy key",
                                         profile=profile)
            [req] = await self.wait_pending(1, profile)
            self.assertEqual(req["profile"], profile)
            self.assertEqual(req["kind"], "secret")
            self.assertNotIn("secret", {k for k in req if k != "kind"})
            st, res = await self.respond({"id": req["id"], "profile": profile, "action": "secret", "secret": CANARY})
            self.assertEqual((st, res["status"]), (200, "answered"))
            code, out, err = await self.finish(proc)
            self.assertEqual(code, 0, err)
            path = Path(out.strip())
            self.assertEqual(path.parent, self.secdir)
            st_ = path.stat()
            self.assertEqual(stat.S_IMODE(st_.st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.secdir.stat().st_mode), 0o700)
            self.assertNotIn(CANARY, out + err)
            self.assertEqual(path.read_text(), CANARY)        # first read …
            for _ in range(40):
                if not path.exists():
                    break
                await asyncio.sleep(0.05)
            self.assertFalse(path.exists(), "file must be deleted after the first read")
            # single use: answering the same request again fails, and it is listed only as answered (no value)
            st, res = await self.respond({"id": req["id"], "profile": profile, "action": "secret", "secret": CANARY})
            self.assertEqual(st, 404)
            data = await self.listing()
            self.assertEqual(data["pending"], [])
            self.assertEqual(data["recent"][0]["status"], "answered")
            self.assertNotIn(CANARY, json.dumps(data))

    async def test_ttl_deletes_unread_file(self):
        proc = await self.run_helper("secret", "--label", "x", "--ttl", "10")
        [req] = await self.wait_pending()
        await self.respond({"id": req["id"], "profile": "juliet", "action": "secret", "secret": CANARY})
        code, out, _ = await self.finish(proc)
        path = Path(out.strip())
        self.assertTrue(path.exists())
        self.assertGreater(path.stat().st_mtime, time.time() + 5)   # expiry stamped as mtime for the sweep
        await asyncio.sleep(11.5)
        self.assertFalse(path.exists(), "unread file must disappear after its TTL")

    async def test_askpass_export_line(self):
        proc = await self.run_helper("secret", "--label", "sudo password", "--askpass")
        [req] = await self.wait_pending()
        await self.respond({"id": req["id"], "profile": "juliet", "action": "secret", "secret": CANARY})
        code, out, err = await self.finish(proc)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("export ASK_OWNER_SECRET_FILE=/"))
        self.assertIn(f"SSH_ASKPASS={ROOT}/tools/ask-owner-askpass", out)
        self.assertIn("SSH_ASKPASS_REQUIRE=force", out)
        self.assertNotIn(CANARY, out + err)

    async def test_cancel_by_owner(self):
        proc = await self.run_helper("secret", "--label", "API key")
        [req] = await self.wait_pending()
        st, _ = await self.respond({"id": req["id"], "profile": "juliet", "action": "cancel"})
        self.assertEqual(st, 200)
        code, out, err = await self.finish(proc)
        self.assertEqual(code, 3)
        self.assertEqual(out, "")
        self.assertIn("cancelled", err)
        self.assertEqual(list(self.secdir.glob("s-*")) if self.secdir.exists() else [], [])

    async def test_wrong_profile_cannot_answer(self):
        proc = await self.run_helper("secret", "--label", "for juliet only")
        [req] = await self.wait_pending()
        for other in ("bravo", "tango", "delta", "", None):
            st, res = await self.respond({"id": req["id"], "profile": other, "action": "secret", "secret": CANARY})
            self.assertEqual(st, 404, other)
        st, _ = await self.respond({"id": "x" * 24, "profile": "juliet", "action": "secret", "secret": CANARY})
        self.assertEqual(st, 404)
        await self.respond({"id": req["id"], "profile": "juliet", "action": "cancel"})
        await self.finish(proc)

    async def test_post_requires_origin_and_header(self):
        proc = await self.run_helper("secret", "--label", "x")
        [req] = await self.wait_pending()
        body = {"id": req["id"], "profile": "juliet", "action": "secret", "secret": CANARY}
        st, _ = await self.respond(body, headers={"Host": "localhost:9122", "Origin": "http://localhost:9122"})
        self.assertEqual(st, 403)
        st, _ = await self.respond(body, headers={**HDR, "Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _ = await self.respond(body, headers={"Host": "evil.example", "Origin": "http://evil.example", "X-HAM-Request": "1"})
        self.assertIn(st, (403, 421))
        self.assertEqual(len((await self.listing())["pending"]), 1, "still pending after refused posts")
        await self.respond({"id": req["id"], "profile": "juliet", "action": "cancel"})
        await self.finish(proc)

    async def test_secret_validation(self):
        proc = await self.run_helper("secret", "--label", "x")
        [req] = await self.wait_pending()
        for bad in ("", "a\nb", "x" * 5000, 123, None):
            st, _ = await self.respond({"id": req["id"], "profile": "juliet", "action": "secret", "secret": bad})
            self.assertEqual(st, 400, repr(bad)[:20])
        st, _ = await self.respond({"id": req["id"], "profile": "juliet", "action": "done", "ok": True})
        self.assertEqual(st, 400)
        await self.respond({"id": req["id"], "profile": "juliet", "action": "cancel"})
        await self.finish(proc)

    async def test_helper_gone_cancels_request(self):
        proc = await self.run_helper("secret", "--label", "x")
        await self.wait_pending()
        proc.kill()
        await proc.wait()
        for _ in range(50):
            if not (await self.listing())["pending"]:
                break
            await asyncio.sleep(0.05)
        data = await self.listing()
        self.assertEqual(data["pending"], [])
        self.assertEqual(data["recent"][0]["status"], "cancelled")


class Expiry(Base):
    async def test_request_expires(self):
        with mock.patch.object(owner_input, "MIN_TIMEOUT", 1):
            r, w = await asyncio.open_unix_connection(str(self.base / "agent.sock"))
            tok = (self.base / "tokens" / "juliet.token").read_text().strip()
            with mock.patch.dict(os.environ, {"HERMES_HOME": str(self.fakehome / "profiles" / "juliet")}):
                w.write(json.dumps({"v": 1, "op": "secret", "profile": "juliet", "token": tok, "label": "x",
                                    "timeout": 1}).encode() + b"\n")
                await w.drain()
                first = json.loads(await r.readline())
            self.assertTrue(first["ok"])
            final = json.loads(await asyncio.wait_for(r.readline(), 5))
            self.assertEqual(final, {"status": "expired"})
            w.close()
        st, _ = await self.respond({"id": first["id"], "profile": "juliet", "action": "secret", "secret": CANARY})
        self.assertEqual(st, 404)
        self.assertEqual((await self.listing())["recent"][0]["status"], "expired")


class Refusals(Base):
    async def test_unknown_profile_and_bad_token(self):
        code, out, err = await self.finish(await self.run_helper("secret", "--label", "x", profile="intruder"))
        self.assertEqual(code, 5)   # no token file for that profile
        (self.base / "tokens" / "intruder.token").write_text("guess\n")
        os.chmod(self.base / "tokens" / "intruder.token", 0o600)
        code, out, err = await self.finish(await self.run_helper("secret", "--label", "x", profile="intruder"))
        self.assertEqual(code, 6)
        self.assertIn("unknown agent profile", err)
        # a wrong token (the helper and server share the file, so speak the protocol directly)
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(self.fakehome / "profiles" / "tango")}):
            r, w = await asyncio.open_unix_connection(str(self.base / "agent.sock"))
            w.write(json.dumps({"v": 1, "op": "secret", "profile": "tango", "token": "wrong", "label": "x"}).encode() + b"\n")
            await w.drain()
            res = json.loads(await asyncio.wait_for(r.readline(), 5))
            w.close()
        self.assertEqual(res, {"ok": False, "error": "refused: bad or missing profile token"})
        tok = self.base / "tokens" / "tango.token"
        os.chmod(tok, 0o644)
        code, out, err = await self.finish(await self.run_helper("secret", "--label", "x", profile="tango"))
        self.assertEqual(code, 6)
        self.assertIn("mode 600", err)
        os.chmod(tok, 0o600)

    async def test_claiming_another_profile_is_refused(self):
        """A process running as juliet (HERMES_HOME) that sends bravo' token is refused by the peer check."""
        tok = (self.base / "tokens" / "bravo.token").read_text().strip()
        code = ("import json,os,socket,sys;s=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);"
                "s.sendall((json.dumps({'v':1,'op':'secret','profile':'bravo','token':sys.argv[2],'label':'x'})+'\\n').encode());"
                "print(s.recv(4096).decode())")
        env = self.env("juliet")
        env["HERMES_HOME"] = str(config.HERMES_HOME / "profiles" / "juliet")
        proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", code, str(self.base / "agent.sock"), tok,
                                                    env=env, stdout=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate()
        self.assertIn("different profile", out.decode())
        self.assertEqual((await self.listing())["pending"], [])

    async def test_no_profile_env(self):
        env = self.env()
        env.pop("HERMES_HOME")
        code, out, err = await self.finish(await self.run_helper("secret", "--label", "x", env=env))
        self.assertEqual(code, 6)
        self.assertIn("which agent profile", err)

    async def test_rate_limit_pending(self):
        procs = [await self.run_helper("secret", "--label", f"n{i}") for i in range(3)]
        await self.wait_pending(3)
        code, out, err = await self.finish(await self.run_helper("secret", "--label", "n4"))
        self.assertEqual(code, 6)
        self.assertIn("maximum number of requests", err)
        # other profiles are not blocked by juliet' requests
        p2 = await self.run_helper("confirm", "--question", "ok?", profile="delta")
        items = await self.wait_pending(1, "delta")
        await self.respond({"id": items[0]["id"], "profile": "delta", "action": "confirm", "answer": True})
        self.assertEqual((await self.finish(p2))[0], 0)
        for r in (await self.listing())["pending"]:
            await self.respond({"id": r["id"], "profile": r["profile"], "action": "cancel"})
        for p in procs:
            await self.finish(p)

    async def test_server_down(self):
        await self.broker.stop()
        code, out, err = await self.finish(await self.run_helper("secret", "--label", "x"))
        self.assertEqual(code, 5)
        self.assertIn("not running", err)
        code, out, err = await self.finish(await self.run_helper("status"))
        self.assertEqual(code, 5)

    async def test_status(self):
        code, out, err = await self.finish(await self.run_helper("status", profile="bravo"))
        self.assertEqual(code, 0)
        self.assertIn("'bravo'", out)


class TerminalAndConfirm(Base):
    async def test_terminal_done_with_output_and_watch(self):
        for profile in PROFILES:
            proc = await self.run_helper("terminal", "--command", "ssh-copy-id user@192.0.2.10", "--reason",
                                         "add my key", "--watch-for", "Number of key(s) added", profile=profile)
            [req] = await self.wait_pending(1, profile)
            self.assertEqual(req["kind"], "terminal")
            self.assertEqual(req["command"], "ssh-copy-id user@192.0.2.10")
            self.assertEqual(req["watch_for"], "Number of key(s) added")
            st, _ = await self.respond({"id": req["id"], "profile": profile, "action": "done", "ok": True,
                                        "output": "Number of key(s) added: 1\nNow try logging in"})
            self.assertEqual(st, 200)
            code, out, err = await self.finish(proc)
            self.assertEqual(code, 0, err)
            self.assertIn("says it worked", out)
            self.assertIn("appears in the shared output", out)
            self.assertIn("| Number of key(s) added: 1", out)

    async def test_terminal_failed_status_only(self):
        proc = await self.run_helper("terminal", "--command", "sudo apt upgrade")
        [req] = await self.wait_pending()
        await self.respond({"id": req["id"], "profile": "juliet", "action": "done", "ok": False})
        code, out, err = await self.finish(proc)
        self.assertEqual(code, 1)
        self.assertIn("did NOT work", out)
        self.assertIn("no output was shared", out)

    async def test_terminal_output_is_redacted(self):
        proc = await self.run_helper("terminal", "--command", "x")
        [req] = await self.wait_pending()
        await self.respond({"id": req["id"], "profile": "juliet", "action": "done", "ok": True,
                            "output": "API_KEY=sk-abcdefghijklmnopqrstuvwxyz"})
        code, out, err = await self.finish(proc)
        self.assertNotIn("sk-abcdefghijklmnop", out)

    async def test_input_alias_for_bravo(self):
        """`ask-owner input` (no word 'secret', which Bravo' business gate blocks) behaves like `secret`."""
        proc = await self.run_helper("input", "--label", "Booking site password", profile="bravo")
        [req] = await self.wait_pending(1, "bravo")
        self.assertEqual(req["kind"], "secret")
        await self.respond({"id": req["id"], "profile": "bravo", "action": "secret", "secret": CANARY})
        code, out, err = await self.finish(proc)
        self.assertEqual(code, 0)
        self.assertEqual(Path(out.strip()).read_text(), CANARY)
        self.assertNotIn(CANARY, out + err)

    async def test_confirm_no(self):
        proc = await self.run_helper("confirm", "--question", "Reboot now?", profile="tango")
        [req] = await self.wait_pending()
        await self.respond({"id": req["id"], "profile": "tango", "action": "confirm", "answer": False})
        code, out, err = await self.finish(proc)
        self.assertEqual((code, "answered no" in out), (1, True))


class Askpass(Base):
    async def _fake_parent(self, name, env):
        """Run `ask-owner askpass` from a parent process whose comm is `name` (a symlink to python)."""
        d = self.tmp / "bin"
        d.mkdir(exist_ok=True)
        link = d / name
        if not link.exists():
            link.symlink_to(sys.executable)
        code = ("import subprocess,sys;r=subprocess.run([sys.argv[1],'askpass','user@host password:'],capture_output=True);"
                "sys.stdout.write('RC=%d\\nOUT=%s\\nERR=%s' % (r.returncode, r.stdout.decode(), r.stderr.decode()))")
        return await asyncio.create_subprocess_exec(str(link), "-I", "-c", code, str(HELPER), env=env,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

    async def test_askpass_live_only_for_ssh_parent(self):
        # refused when run directly by an agent's shell/python: nothing printed, no request made
        proc = await self.run_helper("askpass", "pw:")
        code, out, err = await self.finish(proc)
        self.assertEqual((code, out), (6, ""))
        self.assertIn("only answers ssh/sudo", err)
        self.assertEqual((await self.listing())["pending"], [])
        # from "ssh": the prompt becomes the label, the answer goes only to ssh's pipe
        proc = await self._fake_parent("ssh", self.env("bravo", ASK_OWNER_PURPOSE="copy key to desktop"))
        [req] = await self.wait_pending()
        self.assertEqual(req["label"], "user@host password:")
        self.assertEqual(req["purpose"], "copy key to desktop")
        await self.respond({"id": req["id"], "profile": "bravo", "action": "secret", "secret": CANARY})
        out, _ = await asyncio.wait_for(proc.communicate(), 20)
        text = out.decode()
        self.assertIn("RC=0", text)
        self.assertIn(f"OUT={CANARY}\n", text)   # the 'ssh' parent got it (this is ssh's pipe, not a transcript)

    async def test_askpass_reads_file_once(self):
        proc = await self.run_helper("secret", "--label", "sudo")
        [req] = await self.wait_pending()
        await self.respond({"id": req["id"], "profile": "juliet", "action": "secret", "secret": CANARY})
        code, out, err = await self.finish(proc)
        f = out.strip()
        env = self.env(ASK_OWNER_SECRET_FILE=f)
        proc = await self._fake_parent("sudo", env)
        text = (await asyncio.wait_for(proc.communicate(), 20))[0].decode()
        self.assertIn(f"OUT={CANARY}\n", text)
        self.assertFalse(Path(f).exists())
        proc = await self._fake_parent("sudo", env)
        text = (await asyncio.wait_for(proc.communicate(), 20))[0].decode()
        self.assertIn("RC=7", text)
        self.assertNotIn(CANARY, text)

    async def test_askpass_rejects_foreign_file(self):
        other = self.shm / "s-notours"
        other.write_text(CANARY)
        os.chmod(other, 0o600)
        proc = await self._fake_parent("ssh", self.env(ASK_OWNER_SECRET_FILE=str(other)))
        text = (await asyncio.wait_for(proc.communicate(), 20))[0].decode()
        self.assertIn("RC=6", text)
        self.assertNotIn(f"OUT={CANARY}", text)
        self.assertTrue(other.exists())


class RedactionLayer(unittest.TestCase):
    def test_registered_secret_is_masked_everywhere(self):
        value = "zz-" + secrets.token_hex(5)
        redact.register_secret(value)
        self.assertNotIn(value, redact.redact_text(f"tool output: {value} done"))
        self.assertNotIn(value, json.dumps(redact.mask_live_tree({"rows": [{"text": f"x {value}"}]})))
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.addFilter(redact.SecretLogFilter())
        lg = logging.getLogger("oi.test.redact")
        lg.addHandler(h)
        lg.warning("leak %s here", value)
        lg.removeHandler(h)
        self.assertNotIn(value, buf.getvalue())
        self.assertIn(redact.LIVE_MASK, buf.getvalue())

    def test_ttl(self):
        redact.register_secret("short-lived-x", ttl=-1)
        self.assertEqual(redact.mask_live_secrets("short-lived-x"), "short-lived-x")


class ZZCanaryScan(unittest.TestCase):
    """Runs last (alphabetical): the canary must appear nowhere it could leak to."""

    def test_canary_absent(self):
        self.assertTrue(SEEN_OUTPUT, "the flow tests must have run first")
        blob_out = "\n".join(SEEN_OUTPUT)
        self.assertNotIn(CANARY, blob_out, "helper output (agent transcript) contains the secret")
        self.assertNotIn(CANARY, "\n".join(SEEN_SNAPSHOTS), "browser-facing data contains the secret")
        self.assertNotIn(CANARY, LOG_BUF.getvalue(), "logs contain the secret")
        # What Hermes would store: the helper's output as a tool result row in a session database.
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "state.db"
            con = sqlite3.connect(db)
            con.execute("create table messages (id integer primary key, role text, content text)")
            con.executemany("insert into messages (role, content) values ('tool', ?)", [(o,) for o in SEEN_OUTPUT])
            con.commit()
            con.close()
            self.assertGreater(db.stat().st_size, 0)
            self.assertNotIn(CANARY.encode(), db.read_bytes())
        # Nothing in the project tree either (sources, data, backups, logs).
        for p in ROOT.rglob("*"):
            if p.is_file() and ".venv" not in p.parts and p.stat().st_size < 50_000_000:
                try:
                    self.assertNotIn(CANARY.encode(), p.read_bytes(), str(p))
                except OSError:
                    pass
        print(f"\n[canary scan] {CANARY[:10]}… absent from {len(SEEN_OUTPUT)} helper outputs, "
              f"{len(SEEN_SNAPSHOTS)} browser payloads, {len(LOG_BUF.getvalue())} bytes of logs, a temp state.db "
              f"and the project tree", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
