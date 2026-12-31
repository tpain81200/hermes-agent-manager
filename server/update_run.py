"""Installs a new version in place of the running server, tries it, and goes back when it does not work.

server/updates.py ends the server and turns its process into this program (exec), so the process number the service manager
watches stays the same. At the end this program turns itself into the server again: the new version, or the old one.
Standard library only, started with -I: it must work while the files and packages of the app are being replaced."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

STEADY = 3  # seconds a new version has to keep answering


class Failed(Exception):
    pass


class Stopped(BaseException):
    """The service was stopped in the middle."""


def _stopped(*_):
    raise Stopped


def drop(path: Path):
    if path.is_symlink():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, ignore_errors=True)


class Run:
    def __init__(self, job: dict):
        self.job, self.app, self.child, self.swapped, self.merged = job, Path(job["app"]), None, False, False
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tell(self, **kw):
        print("update:", kw.get("error") or kw.get("step") or kw.get("state"), flush=True)
        path = Path(self.job["status"])
        tmp = path.with_name(path.name + ".new")
        try:
            old = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            old = {}
        try:
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump({**old, "from": self.job["from"], "to": self.job["to"], "error": "", **kw, "at": time.time()}, f)
            os.replace(tmp, path)
        except OSError as exc:
            print("update: the state could not be saved:", exc, flush=True)

    def git(self, *args) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"LC_ALL": "C"}
        r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.app, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        if r.returncode:
            print("update: git", args[0], "failed:", r.stderr.strip()[-600:], flush=True)
            raise Failed("The new files could not be put in place.")
        return r.stdout.strip()

    def install(self):
        if self.git("rev-parse", "HEAD") != self.job["old"]:
            raise Failed("The folder of the app changed in the meantime.")
        self.merged = True
        self.git("merge", "--quiet", "--ff-only", self.job["new"])
        if self.job["venv"]:
            new, now, old = (self.app / n for n in (".venv.new", ".venv", ".venv.old"))
            self.swapped = True
            os.rename(now, old)
            os.rename(new, now)

    def healthy(self) -> bool:
        try:
            with self.http.open(self.job["health"], timeout=2) as r:
                d = json.load(r)
            return d.get("ok") is True and d.get("version") == self.job["to"]
        except (OSError, ValueError, AttributeError):
            return False

    def try_it(self):
        # No byte code: it is told apart by time in seconds and size only, and this file may be replaced again right away.
        self.child = subprocess.Popen(self.job["argv"], cwd=self.job["cwd"], env={**os.environ, "HAM_UPDATE_TRIAL": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        end, since = time.monotonic() + self.job["wait"], None
        while time.monotonic() < end:
            if self.child.poll() is not None:
                raise Failed("The new version stopped right after the start.")
            if self.healthy():
                since = since or time.monotonic()
                if time.monotonic() - since >= STEADY:
                    return
            else:
                since = None
            time.sleep(0.3)
        raise Failed("The new version did not answer after the start.")

    def end_child(self):
        c, self.child = self.child, None
        if c is None or c.poll() is not None:
            return
        c.terminate()
        try:
            c.wait(40)
        except subprocess.TimeoutExpired:
            c.kill()
            c.wait()

    def back(self):
        if self.swapped:
            now, old = self.app / ".venv", self.app / ".venv.old"
            if old.exists():
                if now.exists():
                    os.rename(now, self.app / ".venv.new")
                os.rename(old, now)
        if self.merged and self.git("rev-parse", "HEAD") != self.job["old"]:
            self.git("reset", "--quiet", "--keep", self.job["old"])  # --keep: never throws away somebody's change

    def go_back(self, why: str):
        self.end_child()
        try:
            self.back()
            self.tell(state="failed", step="", error=f"{why} The server went back to version {self.job['from']}. The server log says more.")
        except (Failed, OSError, subprocess.SubprocessError) as exc:
            print("update: going back failed:", exc, flush=True)
            self.tell(state="failed", step="", error=f"{why} Going back did not work either: on the server, in the folder of the app, run: git reset --keep {self.job['old'][:12]} && ./install.sh")

    def run(self) -> bool:
        """False: the service was stopped, so nothing is started any more."""
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, _stopped)
        go_on = True
        try:
            self.tell(state="installing", step="Putting the new version in place")
            self.install()
            self.tell(state="starting", step="Starting the new version")
            self.try_it()
            self.end_child()
            self.tell(state="done", step="")
        except Stopped:
            go_on = False
        except (Failed, OSError, ValueError, subprocess.SubprocessError) as exc:
            why = str(exc) if isinstance(exc, Failed) else "The update did not work."
            if not isinstance(exc, Failed):
                print("update:", type(exc).__name__, exc, flush=True)
            try:
                self.go_back(why)
            except Stopped:
                go_on = False
        if not go_on:
            for s in (signal.SIGTERM, signal.SIGINT):
                signal.signal(s, signal.SIG_IGN)
            self.go_back("The server was stopped during the update.")
        for n in (".venv.new", ".venv.old"):
            drop(self.app / n)
        return go_on


def main():
    file = Path(sys.argv[1])
    job = json.loads(file.read_text("utf-8"))
    file.unlink()
    if Run(job).run():
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, signal.SIG_DFL)
        os.chdir(job["cwd"])
        sys.stdout.flush()
        os.execv(job["argv"][0], job["argv"])


if __name__ == "__main__":
    main()
