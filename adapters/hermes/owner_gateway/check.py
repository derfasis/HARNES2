"""One real turn of the owner's chat without the owner, for an engineer's bounded check.

    python adapters/hermes/owner_gateway/check.py "сообщение владельца"

Hermes runs the way the Telegram gateway runs it - same settings, same toolsets, the partner-desk
plugin, the desk - but the message comes from the command line. The turn works on a temporary copy
of the gateway home with a throwaway memory bank, and both are removed afterwards, so the owner's
sessions and long-term memory are not touched.

What stays real: the model call, the partner's browser, search and the desk service. A message that
makes the partner write puts real entries into his notebook; ask him to look, not to record.

Why not `launch.py -z "..."`: that is Hermes' CLI platform, not the owner's chat. It adds Hermes'
skills index and CLI tools to the request, and it writes its session and its memories into the live
gateway home. On 2026-11-29 the model route answered such a request HTTP 429 three times while it
accepted this turn a minute later.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LIVE = ROOT / "data" / "hermes-gateway"
PLATFORM = "telegram"


def prepare(live: Path, home: Path, bank: str) -> dict:
    """A copy of what makes the chat what it is, with the memory pointed at a throwaway bank."""
    for name in ("config.yaml", ".env", "SOUL.md"):
        shutil.copyfile(live / name, home / name)
    if (live / "plugins").is_dir():
        shutil.copytree(live / "plugins", home / "plugins")
    memory = json.loads((live / "hindsight" / "config.json").read_text(encoding="utf-8")) if (live / "hindsight" / "config.json").is_file() else {}
    if memory:
        (home / "hindsight").mkdir()
        (home / "hindsight" / "config.json").write_text(json.dumps({**memory, "bank_id": bank}), encoding="utf-8")
    return memory


def cleanup(home: Path, memory: dict, bank: str) -> list[str]:
    """Remove the throwaway bank and the copy. The copy holds the gateway's .env, so that file goes first."""
    left = []
    if memory.get("api_url"):
        try:
            urllib.request.urlopen(urllib.request.Request(f"{memory['api_url']}/v1/default/banks/{bank}", method="DELETE"), timeout=120).close()
        except Exception:
            left.append(f"memory bank {bank} (delete it by hand)")
    (home / ".env").unlink(missing_ok=True)
    for _ in range(10):  # the browser helper Hermes starts keeps the folder open for a moment
        shutil.rmtree(home, ignore_errors=True)
        if not home.exists():
            break
        time.sleep(1)
    else:
        left.append(f"empty folder {home}")
    return left


def turn(home: Path, live: Path, message: str, usage: Path) -> None:
    """The child process: Hermes' own one-shot, built as the gateway builds a Telegram turn."""
    os.environ["HERMES_HOME"] = str(home)
    os.environ["HERMES_LAZY_INSTALL_TARGET"] = str(live / "packages")
    os.environ["HARNES2_ROOT"] = str(ROOT)
    os.chdir(home)
    sys.path.insert(0, str(ROOT / "runtime" / "hermes-agent"))
    sys.path.insert(0, str(ROOT / "adapters" / "hermes"))
    from prompt_scope import omit_host_environment

    omit_host_environment()
    import run_agent

    agent = run_agent.AIAgent

    class TelegramAgent(agent):
        def __init__(self, *args, **kwargs):
            kwargs["platform"] = PLATFORM  # the prompt, hooks and tools of the owner's chat
            super().__init__(*args, **kwargs)

    run_agent.AIAgent = TelegramAgent
    from hermes_cli.config import load_config
    from hermes_cli.tools_config import _get_platform_tools

    toolsets = sorted(_get_platform_tools(load_config(), PLATFORM))
    sys.argv = ["hermes", "-z", message, "-t", ",".join(toolsets), "--usage-file", str(usage)]
    from hermes_cli.main import main as hermes

    hermes()


def main() -> int:
    if len(sys.argv) == 5 and sys.argv[1] == "--turn":
        turn(Path(sys.argv[2]), LIVE, sys.argv[3], Path(sys.argv[4]))
        return 0
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        sys.exit('Usage: check.py "<owner message>"')
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not (LIVE / "config.yaml").is_file():
        sys.exit("The owner chat is not set up yet. Run: npm run chat:setup")
    home, bank = Path(tempfile.mkdtemp(prefix="harnes2-chat-check-")), f"check-{uuid.uuid4().hex[:12]}"
    usage = Path(tempfile.gettempdir()) / f"{home.name}.usage.json"
    memory, started = {}, time.time()
    try:
        memory = prepare(LIVE, home, bank)
        done = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--turn", str(home), sys.argv[1], str(usage)],
                              env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
        sys.stdout.write(done.stdout.decode("utf-8", "replace").strip() + "\n")
        if done.returncode:
            # Hermes redacts secrets in what it logs; its start-up notices are left out.
            noise = ("check_fn", "is vulnerable")
            tail = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line.strip() and not any(word in line for word in noise)]
            sys.stdout.write("\n".join(tail[-15:]) + "\n")
        spent = json.loads(usage.read_text(encoding="utf-8")) if usage.is_file() else {}
        print(f"[exit={done.returncode} · {round(time.time() - started)} s · " + " · ".join(
            f"{key}={spent[key]}" for key in ("provider", "model", "api_calls", "input_tokens", "output_tokens") if key in spent) + "]")
        return done.returncode
    finally:
        usage.unlink(missing_ok=True)
        for item in cleanup(home, memory, bank):
            print(f"[left behind: {item}]")


if __name__ == "__main__":
    sys.exit(main())
