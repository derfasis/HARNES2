"""Prepare the owner's chat: Hermes' gateway home and its Hindsight memory server.

Nothing here is a second Hermes or a second memory. It writes the files Hermes and Hindsight
read themselves, with their own installers and setup functions where they exist:

* data/hermes-gateway   - the Hermes home: config.yaml, .env, SOUL.md, the partner-desk plugin,
                          the Hindsight client Hermes pins, the memory provider settings, search;
* data/hindsight/venv   - Hindsight as a local server in its own environment, so the pinned
                          Hermes environment (.venv) is never changed by it.

Safe to run again: existing values the owner set are kept, secrets are never printed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
HOME = ROOT / "data" / "hermes-gateway"
MEMORY = ROOT / "data" / "hindsight" / "venv"
# Hindsight release and the newest publication date any of its dependencies may have. Both are the
# state verified on 2026-11-25; a release is taken only once it is at least a week old.
MEMORY_VERSION, MEMORY_NOT_NEWER_THAN = "1.2.1", "2026-11-18T00:00:00Z"
MEMORY_PROFILE, MEMORY_PORT = "harnes2", 8890
# Memory extraction is many small calls: a fast model, two at a time, on the same local route.
MEMORY_MODEL = "gemini-3-flash"
# The partner's own browser (owner decision, 2026-11-25: a browser with full access and his own
# YOVI account, no technical locks). Hermes attaches to a dedicated Chrome window with its own
# profile, started by scripts/partner-chat.ps1; the owner signs in there himself.
BROWSER_PORT = 9222
# The same Hermes switches the partner's desk runs use (adapters/hermes/runner.py): Hermes'
# guidance for coding agents is off. Memory, his browser and search stay on.
AGENT = {"tool_use_enforcement": False, "execution_guidance": False, "task_completion_guidance": False,
         "parallel_tool_call_guidance": False, "environment_probe": False, "bot_mode_protocol": False, "coding_context": "off",
         "disabled_toolsets": ["code_execution", "computer_use", "delegation", "cronjob", "coding"]}
# Search (owner decision, 2026-11-27): Hermes' own `web` toolset - search and page reading - with
# Keenable, one of the web backends Hermes ships, as the backend.
# Skills (owner decision, 2026-11-30): Hermes' own procedural memory. The partner writes himself
# short instructions for how something is done and reads them next time (`skill_manage`,
# `skill_view`). Only his own: the skills Hermes ships are about programming and are put aside.
# Commands and files on the owner's machine (owner decision, 2026-12-01, "for now", while the chat
# runs on gpt-6.2-sol): Hermes' own `terminal` and `file` toolsets. The owner was told the risk
# first: the machine holds his accounts and keys, and the partner reads pages written by others.
TOOLSETS = ["memory", "session_search", "todo", "clarify", "browser", "web", "skills", "terminal", "file"]
WEB_BACKEND = "keenable"
# The chat may use another model route than the desk (owner decision, 2026-11-28: his ChatGPT
# subscription instead of the Google pool). That route is Hermes' own `openai-codex` provider, and
# the address is the one Hermes writes itself when that provider is chosen in `hermes model`.
SUBSCRIPTION, SUBSCRIPTION_URL = "openai-codex", "https://chatgpt.com/backend-api/codex"
# The memory server can use the subscription too (owner decision, 2026-11-30), through Hindsight's
# own `chatgpt` provider: OpenAI's documented "Sign in with ChatGPT", with a sign-in of its own
# (`npm run chat:login:memory`). Hermes' token is not shared with it: both renew by replacing it.
MEMORY_SUBSCRIPTION = "chatgpt"
MEMORY_ROUTE = ("HINDSIGHT_API_LLM_PROVIDER", "HINDSIGHT_API_LLM_MODEL", "HINDSIGHT_API_LLM_API_KEY", "HINDSIGHT_API_LLM_BASE_URL")
# Runs inside Hindsight's own environment, with the request on stdin (the key never on a command
# line). A new profile is created whole. An existing profile is the owner's: only when the project
# names a route for the memory are its four route settings replaced, and nothing else in it.
PROFILE_CODE = """import json, sys
from hindsight_embed.profile_manager import ProfileManager
request = json.load(sys.stdin); manager = ProfileManager(); name = request["name"]
if not manager.profile_exists(name):
    manager.create_profile(name, request["port"], {**request["settings"], **request["route"]}); print("created")
elif request["enforce"]:
    current = manager.load_profile_config(name)
    wanted = {key: value for key, value in current.items() if key not in request["route_keys"]}
    wanted.update(request["route"])
    if wanted == current:
        print("kept")
    else:
        manager.create_profile(name, request["port"], wanted); print("updated")
else:
    print("kept")
"""
# Voice messages (found 2026-11-30: the owner's first one was not transcribed). Hermes' local
# speech-to-text chose the graphics card by itself and failed on a missing CUDA library, and its
# default language hint is English. Pinned through Hermes' own settings: processor, and a model
# that reads Russian well enough (6 seconds of speech took 2.6 seconds on this machine).
VOICE = {"model": "small", "device": "cpu", "compute_type": "int8"}


def say(text: str) -> None:
    print(text, flush=True)


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                values[key.strip()] = value
    return values


def write_env(path: Path, values: dict[str, str]) -> None:
    kept = [line for line in (path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else [])
            if line.split("=", 1)[0].strip() not in values]
    path.write_text("\n".join(kept + [f"{key}={value}" for key, value in values.items()]) + "\n", encoding="utf-8")


def merged(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in extra.items():
        out[key] = merged(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def runtime() -> dict:
    config = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))["runtime"]
    local = ROOT / "config" / "local.json"
    if local.is_file():
        config = merged(config, json.loads(local.read_text(encoding="utf-8-sig")).get("runtime", {}))
    if not config.get("model") or not config.get("baseUrl"):
        sys.exit("Set runtime.model and runtime.baseUrl in config/local.json first (README.md).")
    return config


def owner_chat() -> dict:
    """`ownerChat` in config/local.json: the chat's own model route. Absent means the desk's route."""
    local = ROOT / "config" / "local.json"
    chat = json.loads(local.read_text(encoding="utf-8-sig")).get("ownerChat", {}) if local.is_file() else {}
    return chat if isinstance(chat, dict) else {}


def chat_route(model: dict, chat: dict | None = None) -> dict:
    """The `model` section of the gateway's config.yaml for the route the chat uses."""
    chat = chat or {}
    provider = chat.get("provider") or "custom"
    if provider == "custom":
        # The key itself stays in .env; Hermes expands the reference.
        return {"default": chat.get("model") or model["model"], "provider": "custom", "base_url": model["baseUrl"], "api_key": "${PARTNER_MODEL_API_KEY}"}
    if provider != SUBSCRIPTION or not isinstance(chat.get("model"), str) or not chat["model"].strip():
        sys.exit(f"ownerChat in config/local.json: provider is 'custom' or '{SUBSCRIPTION}', and '{SUBSCRIPTION}' needs a model name.")
    # No key: the subscription's session is Hermes' own sign-in (npm run chat:login), kept in auth.json.
    return {"default": chat["model"].strip(), "provider": SUBSCRIPTION, "base_url": SUBSCRIPTION_URL}


def gateway_env(project: dict[str, str]) -> dict[str, str]:
    """The bot and the one person it answers. Both come from the owner; nothing is guessed."""
    current = read_env(HOME / ".env")
    token = current.get("TELEGRAM_BOT_TOKEN") or project.get("PARTNER_OWNER_BOT_TOKEN", "")
    owner = current.get("TELEGRAM_ALLOWED_USERS") or project.get("PARTNER_OWNER_TELEGRAM_ID", "")
    if not token or not owner:
        sys.exit("The owner chat needs the owner's bot and the owner's Telegram id. Put PARTNER_OWNER_BOT_TOKEN "
                 "(from @BotFather) and PARTNER_OWNER_TELEGRAM_ID (a number) into .env and run this again.")
    if not all(part.strip().lstrip("-").isdigit() for part in owner.split(",")):
        sys.exit("PARTNER_OWNER_TELEGRAM_ID must be a numeric Telegram id.")
    key = project.get("PARTNER_MODEL_API_KEY", "")
    if not key:
        sys.exit("PARTNER_MODEL_API_KEY is missing in .env.")
    env = {"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_ALLOWED_USERS": owner,
           # Hermes delivers its own notices to a home channel; the only place is the owner's chat.
           "TELEGRAM_HOME_CHANNEL": current.get("TELEGRAM_HOME_CHANNEL") or owner.split(",")[0].strip(),
           "PARTNER_MODEL_API_KEY": key, "HINDSIGHT_TIMEOUT": current.get("HINDSIGHT_TIMEOUT", "120")}
    # The search key is the project's to change: when one runs out the owner puts the next into
    # .env and runs this again. The key is optional in Hermes, so a missing one is not an error
    # here; search without a key has not been tried on this installation.
    search = project.get("KEENABLE_API_KEY") or current.get("KEENABLE_API_KEY", "")
    if search:
        env["KEENABLE_API_KEY"] = search
    return env


def write_config(model: dict, chat: dict | None = None) -> None:
    import yaml  # ships with Hermes

    path = HOME / "config.yaml"
    current = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    # The language the owner speaks to his partner in, for voice messages.
    language = json.loads((ROOT / "partner" / "profile.json").read_text(encoding="utf-8")).get("language") or ""
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    wanted = {
        "platform_toolsets": {"telegram": TOOLSETS},
        "agent": AGENT,
        "tools": {"tool_search": {"enabled": "off"}},
        # backend "off" selects Hermes' built-in browser tools. Its default driver runs model-written
        # Python on this machine and is only offered together with a terminal, which he does not have.
        "browser": {"backend": "off", "cdp_url": f"http://127.0.0.1:{BROWSER_PORT}"},
        "web": {"backend": WEB_BACKEND},
        # His commands start in the project, not in the gateway's own folder.
        "terminal": {"backend": "local", "cwd": str(ROOT)},
        "stt": {"language": language, "local": {**VOICE, "language": language}},
        "checkpoints": {"enabled": False},
        "memory": {"provider": "hindsight"},
        # Hermes' first-message offer to "build a profile" of the user: the owner is not a new user.
        "onboarding": {"profile_build": "off"},
        "plugins": {"enabled": ["partner-desk"]},
        # The partner's own desk: the existing MCP adapter over the business service.
        "mcp_servers": {"desk": {"command": str(python), "args": [str(ROOT / "adapters" / "mcp" / "server.py")], "timeout": 90, "connect_timeout": 30}},
    }
    config = merged(current if isinstance(current, dict) else {}, wanted)
    # Replaced whole, not merged: a route that needs no key must not keep the previous route's key.
    config["model"] = chat_route(model, chat)
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")


def body(path: Path) -> str:
    """A skill's text without its front matter."""
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("---"):
        text = text.split("---", 2)[2].strip()
    return text


def write_soul() -> None:
    """Who the partner is in this chat: his identity, how he talks with the owner, how he keeps his notebook."""
    parts = [(ROOT / "partner" / "identity.md").read_text(encoding="utf-8").strip(),
             body(ROOT / "partner" / "skills" / "owner-chat" / "SKILL.md"),
             body(ROOT / "partner" / "skills" / "notebook" / "SKILL.md")]
    (HOME / "SOUL.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")


def install_plugin() -> None:
    target = HOME / "plugins" / "partner-desk"
    target.mkdir(parents=True, exist_ok=True)
    for name in ("__init__.py", "plugin.yaml"):
        shutil.copyfile(HERE / "partner_desk" / name, target / name)


def own_skills_only(essential: set[str] | None = None) -> int:
    """Leave the partner his own skills. Hermes' marker stops the bundled ones from being copied in
    again, and the ones already copied are moved to the archive folder Hermes does not index -
    moved, not deleted. A skill he wrote himself is not in Hermes' manifest and stays."""
    skills = HOME / "skills"
    (HOME / ".no-bundled-skills").touch()
    manifest = skills / ".bundled_manifest"
    if not manifest.is_file():
        return 0
    if essential is None:  # the few skills Hermes' own prompt points at
        sys.path.insert(0, str(ROOT / "runtime" / "hermes-agent"))
        from agent.skill_utils import ESSENTIAL_SKILLS as essential
    bundled = {line.split(":", 1)[0].strip() for line in manifest.read_text(encoding="utf-8").splitlines() if ":" in line} - set(essential)
    moved = 0
    for document in sorted(skills.glob("**/SKILL.md")):
        if ".archive" in document.parts:
            continue
        head = document.read_text(encoding="utf-8", errors="replace").splitlines()[:12]
        name = next((line.split(":", 1)[1].strip().strip("\"'") for line in head if line.startswith("name:")), document.parent.name)
        target = skills / ".archive" / "bundled" / document.parent.name
        if name in bundled and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(document.parent), str(target))
            moved += 1
    return moved


def memory_client() -> None:
    """The Hindsight client exactly as Hermes pins it, placed by Hermes' own installer next to the
    home (never into .venv), and the provider settings written by the provider itself."""
    os.environ["HERMES_HOME"] = str(HOME)
    os.environ["HERMES_LAZY_INSTALL_TARGET"] = str(HOME / "packages")
    sys.path.insert(0, str(ROOT / "runtime" / "hermes-agent"))
    import hermes_bootstrap  # noqa: F401  (puts the package folder on sys.path)
    from tools.lazy_deps import ensure
    from plugins.memory.hindsight import HindsightMemoryProvider

    ensure("memory.hindsight", prompt=False)
    # recall_sync: memories are looked up for the message being answered, including the first
    # one of a session, instead of for the previous message.
    wanted = {"mode": "local_external", "api_url": f"http://127.0.0.1:{MEMORY_PORT}", "bank_id": "hermes",
              "recall_budget": "mid", "timeout": 120, "recall_sync": True}
    path = HOME / "hindsight" / "config.json"
    current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    # Only what is not set yet: a bank or a budget the owner chose stays his.
    HindsightMemoryProvider().save_config({key: value for key, value in wanted.items() if key not in current}, str(HOME))


def memory_request(model: dict, key: str, chat: dict | None = None) -> dict:
    """What the profile step is asked to do: the settings of a new profile and the memory's model route."""
    memory = (chat or {}).get("memory") or {}
    if memory:
        if memory.get("provider") != MEMORY_SUBSCRIPTION or not isinstance(memory.get("model"), str) or not memory["model"].strip():
            sys.exit(f"ownerChat.memory in config/local.json: provider is '{MEMORY_SUBSCRIPTION}' and it needs a model name.")
        # No key and no address: the provider signs in by itself and calls OpenAI's own API.
        route = {"HINDSIGHT_API_LLM_PROVIDER": MEMORY_SUBSCRIPTION, "HINDSIGHT_API_LLM_MODEL": memory["model"].strip()}
    else:
        route = {"HINDSIGHT_API_LLM_PROVIDER": "openai", "HINDSIGHT_API_LLM_BASE_URL": model["baseUrl"], "HINDSIGHT_API_LLM_API_KEY": key,
                 "HINDSIGHT_API_LLM_MODEL": MEMORY_MODEL}
    return {"name": MEMORY_PROFILE, "port": MEMORY_PORT, "route": route, "route_keys": list(MEMORY_ROUTE), "enforce": bool(memory),
            # The owner writes in Russian: multilingual embeddings and Russian text search.
            "settings": {"HINDSIGHT_API_LLM_MAX_CONCURRENT": "2", "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "onnx",
                         "HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE": "russian"}}


def memory_server(model: dict, key: str, chat: dict | None = None) -> None:
    scripts = MEMORY / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    if not (scripts / ("hindsight-embed.exe" if os.name == "nt" else "hindsight-embed")).exists():
        say(f"Installing Hindsight {MEMORY_VERSION} into its own environment (a few minutes the first time)...")
        if not python.exists():
            subprocess.run(["uv", "venv", str(MEMORY), "--python", "3.11"], check=True)
        subprocess.run(["uv", "pip", "install", "--python", str(python), "--exclude-newer", MEMORY_NOT_NEWER_THAN,
                        "--compile-bytecode", f"hindsight-all=={MEMORY_VERSION}"], check=True)
    result = subprocess.run([str(python), "-c", PROFILE_CODE], input=json.dumps(memory_request(model, key, chat)),
                            capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        sys.exit("Hindsight profile setup failed (details withheld: they may contain the key).")
    outcome = result.stdout.strip().splitlines()[-1]
    say(f"Memory profile '{MEMORY_PROFILE}': {outcome}." + (" Restart the chat (stop, then start) so the memory server reads it." if outcome == "updated" else ""))


def main() -> None:
    model, project = runtime(), read_env(ROOT / ".env")
    HOME.mkdir(parents=True, exist_ok=True)
    env = gateway_env(project)
    write_env(HOME / ".env", env)
    chat = owner_chat()
    write_config(model, chat)
    write_soul()
    install_plugin()
    say("Hermes home: data/hermes-gateway (config, identity, partner-desk plugin).")
    put_aside = own_skills_only()
    say("Skills: the partner's own only" + (f"; {put_aside} of Hermes' bundled ones moved to skills/.archive/bundled." if put_aside else "."))
    memory_client()
    say("Hindsight client: the version Hermes pins, in data/hermes-gateway/packages.")
    # The memory server is installed once per machine; a second checkout reuses it.
    if "--no-memory-server" in sys.argv:
        say("Memory server: left as it is (--no-memory-server).")
    else:
        memory_server(model, env["PARTNER_MODEL_API_KEY"], chat)
    say("Ready. Start the chat with START-PARTNER-CHAT.bat (or: npm run chat:start).")


if __name__ == "__main__":
    main()
