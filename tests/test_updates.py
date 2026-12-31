"""Update notices and the button "Update server".

The second half starts the real server from a throwaway clone of a throwaway repository and updates it, also with versions
that do not start. Without a network. HAM_TEST_SERVICE=user (systemd or launchd, through ./ham service) or =system (a
transient systemd unit without the right to become root, needs sudo) does the same as a real service of this machine."""
import asyncio
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from server import app as appmod, auth, config, settings, updates  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402

SERVICE = os.environ.get("HAM_TEST_SERVICE", "")
PW = "correct horse battery"


class Quiet(GatewayBridge):
    def start(self):
        pass


class Small(unittest.TestCase):
    def test_numbers(self):
        self.assertTrue(updates.newer("0.10.0", "0.9.9"))
        for a, b in (("0.4.0", "0.4.0"), ("0.3.9", "0.4.0"), (None, "0.4.0"), ("0.5.0-rc", "0.4.0"), ("x", "0.4.0"), ("1.0", "0.4.0")):
            self.assertFalse(updates.newer(a, b), (a, b))

    def test_the_same_version_everywhere(self):
        rel = json.loads((ROOT / "release.json").read_text())
        self.assertEqual(rel["version"], config.VERSION)
        self.assertEqual(re.search(r"^## (\S+)", (ROOT / "CHANGELOG.md").read_text(), re.M)[1], config.VERSION)
        self.assertEqual(re.search(r"^version: (\S+)\+\d+", (ROOT / "app/pubspec.yaml").read_text(), re.M)[1], rel["app"])

    def test_where_it_came_from(self):
        for u in ("https://github.com/some-one/a.repo.git", "https://github.com/some-one/a.repo", "git@github.com:some-one/a.repo.git",
                  "ssh://git@github.com/some-one/a.repo", "https://user:secret@github.com/some-one/a.repo.git"):
            self.assertEqual(updates.github(u), "some-one/a.repo", u)
        for u in ("https://github.com.evil.example/a/b", "https://evil.example/github.com/a/b", "/srv/a.git", "git@github-work:a/b.git"):
            self.assertIsNone(updates.github(u), u)

    def test_only_apps_of_this_repository(self):
        def row(tag, title, url):
            return {"tag_name": tag, "name": title, "assets": [{"browser_download_url": url}]}
        base = "https://github.com/o/r/releases/download"
        got = updates.app_releases([row("android-latest", "Android app 0.5.0", f"{base}/android-latest/a.apk"), row("linux-latest", "Linux app (latest)", f"{base}/x"),
                                    row("macos-latest", "macOS app 0.5.0", "https://evil.example/x"), row("other", "Other 9.0.0", f"{base}/y"), "junk"], "o/r")
        self.assertEqual(got, {"android": {"version": "0.5.0", "url": f"{base}/android-latest/a.apk"}})
        self.assertEqual(updates.app_releases({"message": "rate limit"}, "o/r"), {})


class Looking(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        self.asked, self.rel = [], {"version": "9.0.0", "app": "8.0.0", "gateway_restart": []}
        hub = web.Application()

        async def answer(request):
            self.asked.append((request.path_qs, dict(request.headers)))
            if "/repos/" in request.path:
                return web.json_response([{"tag_name": "linux-latest", "name": "Linux app 8.0.0", "assets": [
                    {"browser_download_url": "https://github.com/o/r/releases/download/linux-latest/x.tar.gz"}]}])
            return web.json_response(self.rel)
        hub.router.add_get("/{x:.*}", answer)
        self.hub = TestServer(hub)
        await self.hub.start_server()
        self.addAsyncCleanup(self.hub.close)
        url = str(self.hub.make_url("")).rstrip("/")
        for p in (mock.patch.object(auth, "PASSWORD_FILE", d / "password.json"), mock.patch.object(auth, "LOGINS_FILE", d / "logins.json"),
                  mock.patch.object(config, "HERMES_HOME", d / "hermes"), mock.patch.object(config, "DATA_DIR", d), mock.patch.object(auth, "SETUP_FILE", d / "setup"),
                  mock.patch.object(appmod, "GatewayBridge", Quiet), mock.patch.object(updates, "RAW", url), mock.patch.object(updates, "API", url),
                  mock.patch.object(updates, "source", lambda: ("git@github.com:o/r.git", "main")), mock.patch.dict(os.environ, {"HAM_UPDATE_CHECK": "1"})):
            p.start()
            self.addCleanup(p.stop)
        settings._cache.clear()
        self.app = appmod.make_app(1)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.app._state["port"] = self.client.port
        self.h = {"Origin": f"http://127.0.0.1:{self.client.port}", "X-HAM-Request": "1"}
        auth.set_password(PW)

    async def login(self):
        self.assertEqual((await self.client.post("/api/login", json={"password": PW}, headers=self.h)).status, 200)

    async def boot(self):
        return (await (await self.client.get("/api/bootstrap")).json())["update"]

    async def found(self):
        await self.boot()
        await self.app["updates"].task
        return await self.boot()

    async def test_says_what_is_behind_and_asks_once(self):
        await self.login()
        first = await self.boot()
        self.assertFalse(first["server"]["behind"])
        u = await self.found()
        self.assertEqual(u["server"], {"version": config.VERSION, "latest": "9.0.0", "behind": True, "gateway_restart": False})
        self.assertEqual(u["apps"], {"linux": {"version": "8.0.0", "url": "https://github.com/o/r/releases/download/linux-latest/x.tar.gz"}})
        self.assertEqual((u["app_latest"], u["changelog"]), ("8.0.0", "https://github.com/o/r/blob/main/CHANGELOG.md"))
        for _ in range(3):
            await self.boot()
        self.assertEqual([p for p, _ in self.asked], ["/o/r/main/release.json", "/repos/o/r/releases?per_page=30"])
        self.assertEqual(updates.Checker(self.app).seen["version"], "9.0.0")  # also after a restart
        for _, h in self.asked:
            self.assertEqual(h["User-Agent"], "hermes-agent-manager")
            self.assertFalse({"Cookie", "Authorization", "Referer", "X-Forwarded-For"} & set(h))
            self.assertNotIn(config.VERSION, json.dumps(h))

    async def test_up_to_date_or_ahead_says_nothing(self):
        await self.login()
        for v in (config.VERSION, "0.0.1"):
            self.rel["version"] = v
            self.app["updates"].seen = {}
            self.assertFalse((await self.found())["server"]["behind"])

    async def test_hermes_restart_only_when_a_version_in_between_needs_it(self):
        await self.login()
        for again, want in ((["9.0.0"], True), ([config.VERSION, "0.0.1"], False), (["9.0.1"], False), ("junk", False)):
            self.rel["gateway_restart"] = again
            self.app["updates"].seen = {}
            self.assertEqual((await self.found())["server"]["gateway_restart"], want, again)

    async def test_turned_off_asks_nobody(self):
        await self.login()
        r = await self.client.post("/api/settings", json={"update_check": False}, headers=self.h)
        self.assertFalse((await r.json())["update_check"])
        self.app["updates"].seen = {"version": "9.0.0", "checked_at": 1}
        u = await self.boot()
        self.assertEqual((u["check"], u["server"]["behind"], u["apps"]), (False, False, {}))
        self.assertEqual((await self.client.post("/api/updates/check", json={}, headers=self.h)).status, 409)
        await asyncio.sleep(0.1)
        self.assertEqual(self.asked, [])
        self.assertEqual((await self.client.post("/api/settings", json={"update_check": "no"}, headers=self.h)).status, 400)

    async def test_no_answer_is_said_and_does_not_hurt(self):
        await self.login()
        await self.hub.close()
        u = await self.found()
        self.assertIn("internet", u["error"])
        self.assertFalse(u["server"]["behind"])

    async def test_only_the_owner_from_the_app_itself(self):
        async def send(path="/api/updates/server", body=None, **h):
            return (await self.client.post(path, json={"confirm": True} if body is None else body, headers={**self.h, **h})).status
        with mock.patch.object(updates, "plan", side_effect=AssertionError("must not get here")):
            for path in ("/api/updates/server", "/api/updates/check"):
                self.assertEqual(await send(path), 401)
            await self.login()
            for path in ("/api/updates/server", "/api/updates/check"):
                self.assertEqual(await send(path, Origin="https://evil.example"), 403)
                self.assertEqual(await send(path, **{"X-HAM-Request": ""}), 403)
                self.assertEqual(await send(path, **{"X-HAM-Server": "1"}), 403)  # passed on by another server
                self.assertEqual(await send(path, Authorization="Bearer hamt_wrong"), 401)
            self.assertEqual(await send(body={}), 400)
            with mock.patch.object(config, "ALLOW_WRITES", False):
                self.assertEqual(await send(), 403)
            updates.set_job(state="starting")
            self.assertEqual(await send(), 409)

    async def test_cut_off_update(self):
        for to, want in ((config.VERSION, "done"), ("9.0.0", "failed")):
            updates.set_job(state="starting", to=to, step="x", error="")
            updates.settle()
            self.assertEqual(updates.job()["state"], want)


def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Lab:
    """A repository, a clone of it with a running server, and new versions on demand."""

    def __init__(self, name):
        self.d = Path(tempfile.mkdtemp(prefix="ham-upd-")).resolve()
        self.src, self.app, self.data = self.d / "src", self.d / "app", self.d / "data"
        files = sh("git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "server", "web", "tools", "plugin", "ham", "install.sh",
                   "requirements.txt", "release.json", ".gitignore", cwd=ROOT).splitlines()
        for f in files:
            if (ROOT / f).exists():
                (self.src / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / f, self.src / f)
        sh("git", "init", "-q", "-b", "main", cwd=self.src)
        self.commit("first")
        sh("git", "clone", "-q", str(self.src), str(self.app), cwd=self.d)
        (self.app / ".venv").symlink_to(Path(sys.prefix))
        (self.app / ".git/info/exclude").write_text(".venv\n")  # .gitignore means the folder, not a link
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.name = f"ham-update-test-{os.getpid()}-{name}"
        env = {"HAM_PORT": self.port, "HAM_HOST": "127.0.0.1", "HAM_DATA_DIR": self.data, "HAM_BACKUP_DIR": self.d / "backups", "HAM_HERMES_HOME": self.d / "hermes",
               "HAM_CLAUDE_DIR": self.d / "claude", "HAM_TAILSCALE": 0, "HAM_UPDATE_CHECK": 1, "HAM_SERVICE_NAME": self.name, "HAM_TEST_UPDATE_WAIT": 8,
               "HAM_OWNER_INPUT_DIR": self.d / "oi", "HAM_CRONTAB_FILE": "/dev/null", "HAM_GATEWAY_UNIT": "none", "PYTHONDONTWRITEBYTECODE": 1}
        (self.d / "hermes").mkdir()
        (self.app / "ham.env").write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("HAM_", "HERMES_"))}, **{k: str(v) for k, v in env.items()}}
        self.proc, self.log, self.token = None, open(self.d / "log", "ab"), None

    def commit(self, text):
        sh("git", "add", "-A", cwd=self.src)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", text, cwd=self.src)

    def edit(self, file, old, new):
        s = (self.src / file).read_text()
        assert old in s, old
        (self.src / file).write_text(s.replace(old, new, 1))

    def release(self, version, breaks=None):
        now = json.loads((self.src / "release.json").read_text())["version"]
        self.edit("server/config.py", f'VERSION = "{now}"', f'VERSION = "{version}"')
        self.edit("release.json", f'"version": "{now}"', f'"version": "{version}"')
        if breaks:
            self.edit("server/app.py", "def main():\n", f"def main():\n    {breaks}\n")
        self.commit(version)

    # ---- the service
    def start(self):
        if SERVICE == "user":
            sh("./ham", "service", cwd=self.app)
        elif SERVICE == "system":
            # Like an installation with a unit of its own: a start program outside the folder, and no way to become root.
            launcher = self.d / "launcher.py"
            launcher.write_text(f"import sys\nsys.path.insert(0, {str(self.app)!r})\nfrom server import app\napp.main()\n")
            sh("sudo", "-n", "systemd-run", "--quiet", f"--unit={self.name}", f"--uid={os.getuid()}", f"--gid={os.getgid()}", "-p", "NoNewPrivileges=yes", "-p", "ProtectSystem=strict",
               "-p", "PrivateTmp=no", "-p", f"ReadWritePaths={self.d}", "-p", "Restart=on-failure", "-p", "RestartSec=1", "-p", "CapabilityBoundingSet=", "-p", "ProtectProc=invisible",
               "-p", "RestrictNamespaces=yes", "-p", f"WorkingDirectory={self.app}", "-p", f"EnvironmentFile={self.app / 'ham.env'}", str(self.app / ".venv/bin/python"), str(launcher), cwd=self.d)
        else:
            self.proc = subprocess.Popen(["./ham", "run"], cwd=self.app, env=self.env, stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, start_new_session=True)
        self.until(lambda: self.version(), "the start")

    def pid(self):
        if self.proc:
            return self.proc.pid
        if sys.platform == "darwin":
            return int(re.search(r"^\s*pid = (\d+)", sh("launchctl", "print", f"gui/{os.getuid()}/local.{self.name}", cwd=self.d), re.M)[1])
        return int(sh("systemctl", *(["--user"] if SERVICE == "user" else []), "show", self.name, "-p", "MainPID", "--value", cwd=self.d))

    def stop(self):
        if SERVICE == "user":
            sh("./ham", "stop", cwd=self.app)
        elif SERVICE == "system":
            subprocess.run(["sudo", "-n", "systemctl", "stop", self.name], capture_output=True)
        elif self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(60)

    def close(self):
        self.stop()
        if SERVICE == "user":
            if sys.platform == "darwin":
                (Path.home() / "Library/LaunchAgents" / f"local.{self.name}.plist").unlink(missing_ok=True)
                (Path.home() / "Library/Logs" / f"{self.name}.log").unlink(missing_ok=True)
            else:
                subprocess.run(["systemctl", "--user", "disable", "--quiet", self.name], capture_output=True)
                (Path.home() / ".config/systemd/user" / f"{self.name}.service").unlink(missing_ok=True)
                subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        elif SERVICE == "system":
            subprocess.run(["sudo", "-n", "systemctl", "reset-failed", self.name], capture_output=True)
        self.log.close()
        shutil.rmtree(self.d, ignore_errors=True)

    # ---- talking to it
    def ask(self, path, body=None):
        base = f"http://127.0.0.1:{self.port}"
        h = {"Content-Type": "application/json", "Origin": base, "X-HAM-Request": "1"} | ({"Authorization": f"Bearer {self.token}"} if self.token else {})
        req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def version(self):
        try:
            return self.ask("/healthz")[1]["version"]
        except (OSError, ValueError):
            return None

    def until(self, ok, what, secs=60):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            v = ok()
            if v:
                return v
            time.sleep(0.1)
        self.log.flush()
        raise AssertionError(f"waiting for {what}\n{(self.d / 'log').read_text()[-3000:]}")

    def sign_in(self):
        self.ask("/api/setup", {"code": (self.data / "setup_code").read_text().strip(), "password": PW})
        self.token = self.ask("/api/token", {"password": PW, "client": "test"})[1]["token"]

    def over(self):
        def look():
            try:
                j = self.ask("/api/updates")[1].get("job") or {}
            except OSError:
                return None
            return j if j.get("state") in ("done", "failed") else None
        return self.until(look, "the end of the update")


class Real(unittest.TestCase):
    def setUp(self):
        self.lab = Lab(self._testMethodName[5:].replace("_", "-"))
        self.addCleanup(self.lab.close)
        self.lab.start()
        self.lab.sign_in()

    def head(self):
        return sh("git", "rev-parse", "HEAD", cwd=self.lab.app)

    def clean(self):
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.lab.app), "")
        self.assertEqual([p.name for p in self.lab.app.glob(".venv*")], [".venv"])
        self.assertFalse((self.lab.data / "update_job.json").exists())

    def test_update(self):
        lab, pid = self.lab, self.lab.pid()
        self.assertEqual(lab.ask("/api/updates")[1]["blocked"], "")
        lab.release("0.98.0")
        lab.release("0.99.0")
        self.assertEqual(lab.ask("/api/updates/server", {"confirm": True})[0], 200)
        self.assertEqual(lab.over()["state"], "done")
        self.assertEqual((lab.version(), lab.pid()), ("0.99.0", pid))
        self.assertEqual(self.head(), sh("git", "rev-parse", "HEAD", cwd=lab.src))
        self.clean()
        code, u = lab.ask("/api/updates/server", {"confirm": True})  # still signed in, and nothing left to do
        self.assertEqual((code, u["error"]), (409, "There is nothing newer to install."))
        time.sleep(2)
        self.assertEqual((lab.version(), lab.pid()), ("0.99.0", pid))

    def test_broken_version_goes_back(self):
        lab, pid, head = self.lab, self.lab.pid(), self.head()
        for breaks, why in (("raise RuntimeError('broken')", "stopped right after"), ("time.sleep(600)", "did not answer")):
            lab.release(f"0.99.{lab.port % 7 + len(breaks)}", breaks)
            self.assertEqual(lab.ask("/api/updates/server", {"confirm": True})[0], 200)
            j = lab.over()
            self.assertEqual(j["state"], "failed")
            self.assertIn(why, j["error"])
            self.assertIn(f"back to version {config.VERSION}", j["error"])
            self.assertEqual((lab.version(), lab.pid(), self.head()), (config.VERSION, pid, head))
            self.clean()
            lab.edit("server/app.py", f"    {breaks}\n", "")
        lab.release("0.99.99")  # and a repaired one goes in
        self.assertEqual(lab.ask("/api/updates/server", {"confirm": True})[0], 200)
        self.assertEqual((lab.over()["state"], lab.version(), lab.pid()), ("done", "0.99.99", pid))

    def test_stopped_in_the_middle(self):
        lab, head = self.lab, self.head()
        lab.release("0.99.0", "time.sleep(600)")
        lab.ask("/api/updates/server", {"confirm": True})
        lab.until(lambda: self.head() != head, "the new files")
        time.sleep(1)
        lab.stop()
        lab.until(lambda: self.head() == head, "the old files", 10)
        self.clean()
        lab.start()
        self.assertEqual((lab.version(), lab.over()["state"]), (config.VERSION, "failed"))

    def test_refusals(self):
        lab, head = self.lab, self.head()
        lab.release("0.99.0")

        def refused(text):
            code, r = lab.ask("/api/updates/server", {"confirm": True})
            self.assertEqual(code, 409, r)
            self.assertIn(text, r["error"])
            self.assertEqual((lab.version(), self.head()), (config.VERSION, head))
        readme = lab.app / "requirements.txt"
        old = readme.read_text()
        readme.write_text(old + "# mine\n")
        refused("requirements.txt")
        self.assertEqual(readme.read_text(), old + "# mine\n")
        self.assertIn("requirements.txt", lab.ask("/api/updates")[1]["blocked"])
        readme.write_text(old)
        sh("git", "checkout", "-q", "--detach", cwd=lab.app)
        refused("not on a git branch")
        sh("git", "checkout", "-q", "main", cwd=lab.app)
        (lab.src / "NEW.txt").write_text("theirs")
        lab.commit("a new file")
        (lab.app / "NEW.txt").write_text("mine")
        refused("NEW.txt")
        self.assertEqual((lab.app / "NEW.txt").read_text(), "mine")
        (lab.app / "NEW.txt").unlink()
        sh("git", "remote", "rename", "origin", "elsewhere", cwd=lab.app)
        refused("no git remote named origin")
        sh("git", "remote", "rename", "elsewhere", "origin", cwd=lab.app)
        sh("git", "remote", "set-url", "origin", str(lab.d / "gone"), cwd=lab.app)
        refused("could not be downloaded")
        sh("git", "remote", "set-url", "origin", str(lab.src), cwd=lab.app)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "mine", cwd=lab.app)
        head = self.head()
        refused("changes of its own")
        os.rename(lab.app / ".git", lab.d / "git")
        code, r = lab.ask("/api/updates/server", {"confirm": True})
        self.assertEqual(code, 409)
        self.assertIn("not installed with git clone", r["error"])
        os.rename(lab.d / "git", lab.app / ".git")

    def test_new_packages(self):
        """The environment that was prepared next to the old one is swapped in, and out again when it does not work."""
        if SERVICE and os.environ.get("HAM_TEST_PIP"):  # with the internet: the real thing
            lab = self.lab
            lab.edit("requirements.txt", "aiohappyeyeballs", "# changed\naiohappyeyeballs")
            lab.release("0.99.0")
            self.assertEqual(lab.ask("/api/updates/server", {"confirm": True})[0], 200)
            self.assertEqual(lab.until(lab.over, "it", 300)["state"], "done")
            self.assertFalse((lab.app / ".venv").is_symlink())
            self.assertEqual(lab.version(), "0.99.0")
            self.clean()
            return
        from server import update_run
        app = self.lab.app
        old = self.head()
        self.lab.release("0.99.0")
        sh("git", "fetch", "-q", cwd=app)
        for works in (False, True):
            (app / ".venv.new").mkdir()
            run = update_run.Run({"app": str(app), "old": old, "new": sh("git", "rev-parse", "origin/main", cwd=app), "from": "a", "to": "b", "venv": True,
                                  "status": str(self.lab.d / "status.json")})
            with mock.patch.object(run, "try_it", side_effect=None if works else update_run.Failed("no")), mock.patch.object(signal, "signal"):
                self.assertTrue(run.run())
            self.assertEqual((app / ".venv").is_symlink(), not works)
            self.assertEqual(json.loads((self.lab.d / "status.json").read_text())["state"], "done" if works else "failed")
            self.clean()
            self.assertEqual(self.head() == old, not works)
        (app / ".venv").rmdir()
        (app / ".venv").symlink_to(Path(sys.prefix))


if __name__ == "__main__":
    unittest.main()
