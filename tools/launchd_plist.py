"""Prints the macOS LaunchAgent for `./ham service` (APP, LOG and LABEL come from the environment)."""
import os
import plistlib
import sys

e = os.environ
plistlib.dump({
    "Label": e["LABEL"], "ProgramArguments": ["/bin/bash", e["APP"] + "/ham", "run"], "WorkingDirectory": e["APP"],
    "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5, "ProcessType": "Interactive",
    "StandardOutPath": e["LOG"], "StandardErrorPath": e["LOG"],
    "EnvironmentVariables": {"PATH": e["HOME"] + "/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
}, sys.stdout.buffer)
