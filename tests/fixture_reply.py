#!/usr/bin/python3 -I
"""Disposable ACP adapter. One fixed Buzz action on an expected input."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
from fixture_goose import serve


def charter_response(content, token):
    """Derive a public test answer from the charter delivered over ACP."""
    text = "\n".join(content)
    level, = re.findall(r"Fixture level (Amber|Indigo)\.", text)
    role, = re.findall(r"Fixture role (Writer|Editor)\.", text)
    local = "-Local" if "Fixture exception applies." in text else ""
    return f"{level}-{role}{local} {token}"


def reply(prompt):
    home = Path.home()
    # Any session/prompt before the authorized mention fails the trial.
    with (home / "turns").open("a") as output:
        output.write("turn\n")
    expected = json.loads((home / "expected").read_bytes())
    content = [item.get("text", "") for item in prompt if item.get("type") == "text"]
    if not any(expected["token"] in item for item in content):
        raise ValueError()
    if not re.fullmatch(r"ws://127\.0\.0\.1:[0-9]{1,5}", expected["relay"]):
        raise ValueError()
    response = charter_response(content, expected["token"]) if expected.get("charter") else "Signed fixture reply"
    # Inherit the bridge's signing identity. No key is supplied by the plan.
    subprocess.run([str(TOOLS / "buzz"), "--relay", expected["relay"], "messages", "send",
                    "--channel", expected["channel"], "--reply-to", expected["parent"],
                    "--content", response],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=10, check=True)
    (home / "replied").touch()


if __name__ == "__main__":
    if os.getuid() == 0 or sys.argv[1:] != ["acp"]:
        sys.exit(1)
    try:
        serve(sys.stdin, sys.stdout, on_prompt=reply)
    except Exception:
        sys.exit(1)
