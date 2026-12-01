"""One real turn of the owner's chat without the owner, for an engineer's bounded check.

    python adapters/hermes/owner_gateway/check.py "сообщение владельца"
    python adapters/hermes/owner_gateway/check.py --route openai-codex:<model> "сообщение владельца"

Hermes runs the way the Telegram gateway runs it - same settings, same toolsets, the partner-desk
plugin, the desk - but the message comes from the command line. The turn works on a temporary copy
of the gateway home with a throwaway memory bank, and both are removed afterwards, so the owner's
sessions and long-term memory are not touched.

What stays real: the model call, the partner's browser, search and the desk service. A message that
makes the partner write puts real entries into his notebook; ask him to look, not to record.

--route tries another model route on the copy before the chat is switched to it: `custom:<model>`
is the desk's endpoint with that model, `openai-codex:<model>` is the owner's ChatGPT subscription.

The subscription's sign-in (auth.json) travels with the copy, because Hermes cannot use the route
without it. Hermes renews that session by replacing its refresh token, so whatever the turn changed
in the copy is put back into the live home afterwards; a session renewed only in the copy would
leave the gateway holding a token that no longer works.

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


def prepare(live: Path, home: Path, bank: str, route: str | None = None) -> dict:
    """A copy of what makes the chat what it is, with the memory pointed at a throwaway bank."""
    for name in ("config.yaml", ".env", "SOUL.md"):
        shutil.copyfile(live / name, home / name)
    if route:
        import yaml  # ships with Hermes

        setup = _setup()
        provider, _, model = route.partition(":")
        config = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
        # Only the desk's own endpoint needs the desk's settings; the subscription has its own address.
        config["model"] = setup.chat_route(setup.runtime() if provider == "custom" else {}, {"provider": provider, "model": model})
        (home / "config.yaml").write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    if (live / "plugins").is_dir():
        shutil.copytree(live / "plugins", home / "plugins")
    # His own skills, and Hermes' marker that keeps the bundled ones out, or the copy would be a
    # partner with sixty skills about programming and none of his own.
    if (live / ".no-bundled-skills").is_file():
        (home / ".no-bundled-skills").touch()
    if (live / "skills").is_dir():
        shutil.copytree(live / "skills", home / "skills", ignore=shutil.ignore_patterns(".archive", "*.lock"))
    memory = json.loads((live / "hindsight" / "config.json").read_text(encoding="utf-8")) if (live / "hindsight" / "config.json").is_file() else {}
    if memory:
        (home / "hindsight").mkdir()
        (home / "hindsight" / "config.json").write_text(json.dumps({**memory, "bank_id": bank}), encoding="utf-8")
    return memory


def _setup():
    """setup.py next to this file: the one place that knows how a route is written into config.yaml."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("owner_gateway_setup", HERE / "setup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def carry_auth(live: Path, home: Path) -> bytes | None:
    """Take Hermes' sign-in store into the copy; returns what was taken, to tell later what changed."""
    if not (live / "auth.json").is_file():
        return None
    carried = (live / "auth.json").read_bytes()
    (home / "auth.json").write_bytes(carried)
    return carried


def return_auth(live: Path, home: Path, carried: bytes | None) -> str | None:
    """Put back what the turn changed in the sign-in store, unless the gateway changed its own meanwhile."""
    copy = home / "auth.json"
    if carried is None or not copy.is_file():
        return None
    after = copy.read_bytes()
    copy.unlink()
    if after == carried:
        return None
    target = live / "auth.json"
    if not target.is_file() or target.read_bytes() != carried:
        return ("the sign-in store changed both in the check and in the gateway; the gateway's was kept. "
                "If the chat now asks to sign in again, run: npm run chat:login")
    replacement = target.with_name("auth.json.check")
    replacement.write_bytes(after)
    os.replace(replacement, target)
    return None


def cleanup(home: Path, memory: dict, bank: str) -> list[str]:
    """Remove the throwaway bank and the copy. The copy holds the gateway's .env, so that file goes first."""
    left = []
    if memory.get("api_url"):
        try:
            urllib.request.urlopen(urllib.request.Request(f"{memory['api_url']}/v1/default/banks/{bank}", method="DELETE"), timeout=120).close()
        except Exception:
            left.append(f"memory bank {bank} (delete it by hand)")
    (home / ".env").unlink(missing_ok=True)
    (home / "auth.json").unlink(missing_ok=True)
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

    # The Google route refused requests that carry Hermes' host/terminal block. The subscription
    # does not, and a partner with a terminal has to know what machine he is on.
    if "provider: custom" in (home / "config.yaml").read_text(encoding="utf-8"):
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
    arguments, route = sys.argv[1:], None
    if len(arguments) == 3 and arguments[0] == "--route":
        route, arguments = arguments[1], arguments[2:]
    if len(arguments) != 1 or not arguments[0].strip() or (route is not None and not all(route.partition(":")[::2])):
        sys.exit('Usage: check.py [--route <provider>:<model>] "<owner message>"')
    message = arguments[0]
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not (LIVE / "config.yaml").is_file():
        sys.exit("The owner chat is not set up yet. Run: npm run chat:setup")
    home, bank = Path(tempfile.mkdtemp(prefix="harnes2-chat-check-")), f"check-{uuid.uuid4().hex[:12]}"
    usage = Path(tempfile.gettempdir()) / f"{home.name}.usage.json"
    memory, carried, started = {}, None, time.time()
    try:
        memory = prepare(LIVE, home, bank, route)
        carried = carry_auth(LIVE, home)
        done = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--turn", str(home), message, str(usage)],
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
        warning = return_auth(LIVE, home, carried)
        if warning:
            print(f"[sign-in: {warning}]")
        for item in cleanup(home, memory, bank):
            print(f"[left behind: {item}]")


if __name__ == "__main__":
    sys.exit(main())
