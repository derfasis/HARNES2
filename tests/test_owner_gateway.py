"""The owner's chat gateway pieces that are ours: the partner-desk plugin and the setup helpers.

Hermes itself is not under test here. What is asserted is what our thin layer sends to the local
business service around a chat turn, what it puts in front of the partner, and that the Hermes
home it prepares keeps the partner's boundaries (no terminal, no secrets in config).
"""
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = ROOT / "adapters" / "hermes" / "owner_gateway"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Desk:
    """A loopback stand-in for the business service's /internal/chat/turn."""

    def __init__(self, sections):
        self.sections, self.calls, self.fail = sections, [], False
        desk = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                desk.calls.append({"path": self.path, "authorization": self.headers.get("Authorization"), **body})
                if desk.fail:
                    self.send_response(503); self.end_headers(); return
                answer = {"turn_id": body["turn_id"], "sections": desk.sections} if body["op"] == "begin" else {"turn_id": body["turn_id"], "closed": True}
                payload = json.dumps(answer).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.root = tempfile.TemporaryDirectory()
        runtime = Path(self.root.name) / "data" / "runtime"
        runtime.mkdir(parents=True)
        (runtime / "mcp-connection.json").write_text(json.dumps(
            {"url": f"http://127.0.0.1:{self.server.server_address[1]}", "token": "offline-desk-token"}), encoding="utf-8")

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.root.cleanup()


NOTEBOOK = {"key": "тетрадь", "marker": "[рабочий стол · тетрадь · aaaaaaaaaaaa]", "text": "[рабочий стол · тетрадь · aaaaaaaaaaaa]\n# Моя тетрадь\n- S-0001 чат взаимопиара"}
SITUATION = {"key": "обстановка", "marker": "[рабочий стол · обстановка · bbbbbbbbbbbb]", "text": "[рабочий стол · обстановка · bbbbbbbbbbbb]\n# Где мы сейчас"}


class PartnerDeskPlugin(unittest.TestCase):
    def setUp(self):
        self.desk = Desk([NOTEBOOK, SITUATION])
        self.addCleanup(self.desk.close)
        patcher = mock.patch.dict(os.environ, {"HARNES2_ROOT": self.desk.root.name})
        patcher.start(); self.addCleanup(patcher.stop)
        self.plugin = load("partner_desk_under_test", GATEWAY / "partner_desk" / "__init__.py")

    def test_registers_exactly_the_two_turn_hooks(self):
        hooks = []
        self.plugin.register(type("Ctx", (), {"register_hook": lambda self, name, fn: hooks.append(name)})())
        self.assertEqual(hooks, ["pre_llm_call", "post_llm_call"])

    def test_a_turn_is_opened_with_the_notebook_and_closed_after_the_answer(self):
        injected = self.plugin.begin_turn(session_id="s1", conversation_history=[], platform="telegram", turn_id="t1")
        self.assertEqual(injected, {"context": NOTEBOOK["text"] + "\n\n" + SITUATION["text"]})
        self.plugin.end_turn(session_id="s1", assistant_response="ok")
        self.assertEqual([(call["path"], call["op"], call["turn_id"]) for call in self.desk.calls],
                         [("/internal/chat/turn", "begin", "t1"), ("/internal/chat/turn", "end", "t1")])
        self.assertTrue(all(call["authorization"] == "Bearer offline-desk-token" for call in self.desk.calls))
        self.assertEqual(self.desk.calls[0]["session_id"], "s1")
        # Nothing is left open: a second end for the same session sends nothing.
        self.plugin.end_turn(session_id="s1")
        self.assertEqual(len(self.desk.calls), 2)

    def test_a_section_already_in_the_conversation_is_not_repeated_and_a_changed_one_is(self):
        history = [{"role": "user", "content": "привет", "api_content": "привет\n\n" + NOTEBOOK["text"] + "\n\n" + SITUATION["text"]},
                   {"role": "assistant", "content": "привет"}]
        self.assertIsNone(self.plugin.begin_turn(session_id="s1", conversation_history=history, platform="telegram", turn_id="t2"))
        self.assertEqual(self.desk.calls[-1]["op"], "begin", "the turn is opened even when nothing needs repeating")
        changed = dict(NOTEBOOK, marker="[рабочий стол · тетрадь · cccccccccccc]", text="[рабочий стол · тетрадь · cccccccccccc]\n# Моя тетрадь\n- J-0001")
        self.desk.sections = [changed, SITUATION]
        self.assertEqual(self.plugin.begin_turn(session_id="s1", conversation_history=history, platform="telegram", turn_id="t3"),
                         {"context": changed["text"]})
        # After a compaction the earlier text is gone from the conversation: everything is shown again.
        self.assertEqual(self.plugin.select_sections([changed, SITUATION], [{"role": "user", "content": "сжатая история"}]),
                         changed["text"] + "\n\n" + SITUATION["text"])

    def test_his_browser_is_opened_again_when_the_window_was_closed(self):
        import socket
        listener = socket.socket(); listener.bind(("127.0.0.1", 0)); listener.listen(1)
        self.addCleanup(listener.close)
        with mock.patch.object(self.plugin.subprocess, "run") as run:
            # Something answers on the browser's port: nothing is started.
            self.assertTrue(self.plugin.ensure_browser(listener.getsockname()[1]))
            run.assert_not_called()
            # Nothing answers: the script that opens his window at start is run once more.
            free = socket.socket(); free.bind(("127.0.0.1", 0)); closed = free.getsockname()[1]; free.close()
            with mock.patch.object(self.plugin.os, "name", "nt"):
                self.assertTrue(self.plugin.ensure_browser(closed))
            command = run.call_args.args[0]
            self.assertEqual(command[-2:], ["-Action", "Browser"])
            self.assertTrue(command[-3].endswith("partner-chat.ps1"))
            # A failure to start it never breaks the turn.
            run.side_effect = OSError("no shell")
            with mock.patch.object(self.plugin.os, "name", "nt"):
                self.assertFalse(self.plugin.ensure_browser(closed))

    def test_other_surfaces_and_review_forks_get_neither_the_notebook_nor_a_turn(self):
        self.assertIsNone(self.plugin.begin_turn(session_id="s1", conversation_history=[], platform="cli", turn_id="t1"))
        self.assertIsNone(self.plugin.begin_turn(session_id="s1-review", conversation_history=[], platform="telegram", parent_session_id="s1", turn_id="t1"))
        self.plugin.end_turn(session_id="s1")
        self.assertEqual(self.desk.calls, [])

    def test_when_the_service_is_down_the_partner_is_told_once_and_nothing_leaks(self):
        self.desk.fail = True
        first = self.plugin.begin_turn(session_id="s1", conversation_history=[], platform="telegram", turn_id="t1")
        self.assertEqual(first, {"context": self.plugin.UNAVAILABLE})
        for secret in ("offline-desk-token", self.desk.root.name, "127.0.0.1"):
            self.assertNotIn(secret, first["context"])
        again = self.plugin.begin_turn(session_id="s1", conversation_history=[{"role": "user", "content": "x", "api_content": "x\n\n" + self.plugin.UNAVAILABLE}],
                                       platform="telegram", turn_id="t2")
        self.assertIsNone(again)
        calls = len(self.desk.calls)
        self.plugin.end_turn(session_id="s1")
        self.assertEqual(len(self.desk.calls), calls, "a turn that never opened is not closed")


class GatewaySetup(unittest.TestCase):
    def setUp(self):
        self.setup = load("owner_gateway_setup_under_test", GATEWAY / "setup.py")
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patcher = mock.patch.object(self.setup, "HOME", Path(self.home.name))
        patcher.start(); self.addCleanup(patcher.stop)

    def test_the_chat_uses_the_same_hermes_switches_as_the_desk_runs(self):
        runner = (ROOT / "adapters" / "hermes" / "runner.py").read_text(encoding="utf-8")
        for key in ("tool_use_enforcement", "execution_guidance", "task_completion_guidance", "parallel_tool_call_guidance",
                    "environment_probe", "bot_mode_protocol"):
            self.assertIn(f"{key}: false", runner, key)
            self.assertIs(self.setup.AGENT[key], False, key)
        self.assertIn("coding_context: off", runner)
        self.assertEqual(self.setup.AGENT["coding_context"], "off")
        # No model-written code runs, no cron and no sub-agents in the chat.
        for toolset in ("code_execution", "computer_use", "delegation", "cronjob", "coding"):
            self.assertIn(toolset, self.setup.AGENT["disabled_toolsets"])
            self.assertNotIn(toolset, self.setup.TOOLSETS)
        # Commands and files on the machine are his by the owner's decision of 1 December 2026.
        for toolset in ("terminal", "file"):
            self.assertIn(toolset, self.setup.TOOLSETS)
            self.assertNotIn(toolset, self.setup.AGENT["disabled_toolsets"])
        # The browser is his by the owner's decision of 25 November 2026: on, and not locked down.
        self.assertIn("browser", self.setup.TOOLSETS)
        self.assertNotIn("browser", self.setup.AGENT["disabled_toolsets"])
        # Search is his too (27 November 2026): Hermes' own web toolset, not a tool of ours.
        self.assertIn("web", self.setup.TOOLSETS)
        # And his own skills (30 November 2026): Hermes' procedural memory.
        self.assertIn("skills", self.setup.TOOLSETS)

    def test_config_keeps_the_owners_additions_and_never_holds_the_key(self):
        import yaml

        path = Path(self.home.name) / "config.yaml"
        path.write_text(yaml.safe_dump({"display": {"language": "ru"}, "agent": {"max_turns": 40}}), encoding="utf-8")
        self.setup.write_config({"model": "invented-model", "baseUrl": "http://127.0.0.1:1/v1"})
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual(config["display"], {"language": "ru"})
        self.assertEqual(config["agent"]["max_turns"], 40)
        self.assertEqual(config["model"], {"default": "invented-model", "provider": "custom", "base_url": "http://127.0.0.1:1/v1",
                                           "api_key": "${PARTNER_MODEL_API_KEY}"})
        self.assertEqual(config["platform_toolsets"]["telegram"], self.setup.TOOLSETS)
        self.assertEqual(config["plugins"]["enabled"], ["partner-desk"])
        self.assertEqual(config["memory"]["provider"], "hindsight")
        self.assertEqual(config["onboarding"]["profile_build"], "off")
        self.assertEqual(config["tools"]["tool_search"]["enabled"], "off")
        # He drives his own Chrome window on this machine: no cloud browser, not the owner's profile.
        self.assertEqual(config["browser"], {"backend": "off", "cdp_url": "http://127.0.0.1:9222"})
        # Search goes through the backend the owner chose; a second setup run must not drop it.
        self.assertEqual(config["web"], {"backend": "keenable"})
        # Voice messages: the owner's language, on the processor. Left to itself Hermes picked the
        # graphics card, failed on a missing CUDA library, and its language hint is English.
        language = json.loads((ROOT / "partner" / "profile.json").read_text(encoding="utf-8"))["language"]
        self.assertEqual(config["stt"], {"language": language, "local": {"model": "small", "device": "cpu", "compute_type": "int8", "language": language}})
        self.setup.write_config({"model": "invented-model", "baseUrl": "http://127.0.0.1:1/v1"})
        again = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual(again, config, "running setup twice changes nothing")
        self.assertIn("web", again["platform_toolsets"]["telegram"])
        desk = config["mcp_servers"]["desk"]
        self.assertEqual(Path(desk["args"][0]), ROOT / "adapters" / "mcp" / "server.py")

    def test_env_values_lose_their_quotes_and_the_owner_is_required(self):
        env = Path(self.home.name) / "project.env"
        env.write_text('\ufeffPARTNER_MODEL_API_KEY="invented-key"\nPARTNER_OWNER_BOT_TOKEN=\'1:invented\'\n# comment\nPARTNER_OWNER_TELEGRAM_ID=42\n', encoding="utf-8")
        project = self.setup.read_env(env)
        self.assertEqual(project, {"PARTNER_MODEL_API_KEY": "invented-key", "PARTNER_OWNER_BOT_TOKEN": "1:invented", "PARTNER_OWNER_TELEGRAM_ID": "42"})
        made = self.setup.gateway_env(project)
        self.assertEqual((made["TELEGRAM_BOT_TOKEN"], made["TELEGRAM_ALLOWED_USERS"], made["TELEGRAM_HOME_CHANNEL"]), ("1:invented", "42", "42"))
        # No bot or no owner id means no chat: the gateway never starts open to whoever finds it.
        for missing in ("PARTNER_OWNER_BOT_TOKEN", "PARTNER_OWNER_TELEGRAM_ID"):
            with self.assertRaises(SystemExit):
                self.setup.gateway_env({key: value for key, value in project.items() if key != missing})
        with self.assertRaises(SystemExit):
            self.setup.gateway_env(dict(project, PARTNER_OWNER_TELEGRAM_ID="@someone"))
        # What the owner already set in the gateway's own .env wins over the project values.
        self.setup.write_env(Path(self.home.name) / ".env", {"TELEGRAM_BOT_TOKEN": "2:kept", "TELEGRAM_ALLOWED_USERS": "77"})
        kept = self.setup.gateway_env(project)
        self.assertEqual((kept["TELEGRAM_BOT_TOKEN"], kept["TELEGRAM_ALLOWED_USERS"]), ("2:kept", "77"))

    def test_the_chat_can_use_the_owners_subscription_instead_of_the_desks_route(self):
        import yaml

        desk = {"model": "invented-model", "baseUrl": "http://127.0.0.1:1/v1"}
        key_route = {"default": "invented-model", "provider": "custom", "base_url": "http://127.0.0.1:1/v1", "api_key": "${PARTNER_MODEL_API_KEY}"}
        self.assertEqual(self.setup.chat_route(desk), key_route)
        self.assertEqual(self.setup.chat_route(desk, {}), key_route)
        # Another model on the desk's own endpoint is still the key route.
        self.assertEqual(self.setup.chat_route(desk, {"provider": "custom", "model": "other-model"}), dict(key_route, default="other-model"))
        # The subscription is Hermes' own provider: its address, and no key at all.
        subscription = self.setup.chat_route(desk, {"provider": "openai-codex", "model": " invented-gpt "})
        self.assertEqual(subscription, {"default": "invented-gpt", "provider": "openai-codex", "base_url": "https://chatgpt.com/backend-api/codex"})
        for wrong in ({"provider": "openai-codex"}, {"provider": "openai-codex", "model": "  "}, {"provider": "someone-else", "model": "x"}):
            with self.assertRaises(SystemExit):
                self.setup.chat_route(desk, wrong)
        # Switching the installed chat over drops the key reference of the route it leaves, and back.
        path = Path(self.home.name) / "config.yaml"
        self.setup.write_config(desk)
        self.assertEqual(yaml.safe_load(path.read_text(encoding="utf-8"))["model"], key_route)
        self.setup.write_config(desk, {"provider": "openai-codex", "model": "invented-gpt"})
        switched = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual(switched["model"], subscription)
        self.assertNotIn("PARTNER_MODEL_API_KEY", json.dumps(switched["model"]))
        self.assertIn("web", switched["platform_toolsets"]["telegram"], "nothing else about the chat changes with the route")
        self.setup.write_config(desk)
        self.assertEqual(yaml.safe_load(path.read_text(encoding="utf-8"))["model"], key_route)

    def test_the_memory_follows_the_route_the_project_names_and_otherwise_stays_the_owners(self):
        import io
        import sys
        import types

        desk = {"model": "invented-model", "baseUrl": "http://127.0.0.1:1/v1"}
        default = self.setup.memory_request(desk, "invented-key")
        self.assertEqual(default["route"], {"HINDSIGHT_API_LLM_PROVIDER": "openai", "HINDSIGHT_API_LLM_BASE_URL": "http://127.0.0.1:1/v1",
                                            "HINDSIGHT_API_LLM_API_KEY": "invented-key", "HINDSIGHT_API_LLM_MODEL": self.setup.MEMORY_MODEL})
        self.assertIs(default["enforce"], False)
        named = self.setup.memory_request(desk, "invented-key", {"memory": {"provider": "chatgpt", "model": " invented-small "}})
        # The subscription route carries neither the desk's key nor its address.
        self.assertEqual(named["route"], {"HINDSIGHT_API_LLM_PROVIDER": "chatgpt", "HINDSIGHT_API_LLM_MODEL": "invented-small"})
        self.assertIs(named["enforce"], True)
        self.assertNotIn("invented-key", json.dumps(named))
        for wrong in ({"memory": {"provider": "chatgpt"}}, {"memory": {"provider": "openai-codex", "model": "x"}}):
            with self.assertRaises(SystemExit):
                self.setup.memory_request(desk, "invented-key", wrong)

        # The profile step itself, against a stand-in for Hindsight's profile manager.
        profiles, written = {}, []

        class Manager:
            def profile_exists(self, name): return name in profiles
            def load_profile_config(self, name): return dict(profiles[name])
            def create_profile(self, name, port, config): profiles[name] = {**config, "HINDSIGHT_API_PORT": str(port)}; written.append(name)

        def step(request):
            package, module = types.ModuleType("hindsight_embed"), types.ModuleType("hindsight_embed.profile_manager")
            module.ProfileManager = Manager
            out = io.StringIO()
            with (mock.patch.dict(sys.modules, {"hindsight_embed": package, "hindsight_embed.profile_manager": module}),
                  mock.patch.object(sys, "stdin", io.StringIO(json.dumps(request))), mock.patch.object(sys, "stdout", out)):
                exec(self.setup.PROFILE_CODE, {})
            return out.getvalue().strip()

        self.assertEqual(step(default), "created")
        self.assertEqual(profiles["harnes2"]["HINDSIGHT_API_LLM_API_KEY"], "invented-key")
        self.assertEqual(profiles["harnes2"]["HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE"], "russian")
        # The owner changed something in his profile: a setup run without a named route leaves it all.
        profiles["harnes2"]["HINDSIGHT_API_LLM_MAX_CONCURRENT"] = "5"
        self.assertEqual(step(default), "kept")
        self.assertEqual(len(written), 1)
        # A named route replaces the four route settings and nothing else, once.
        self.assertEqual(step(named), "updated")
        self.assertEqual(profiles["harnes2"], {"HINDSIGHT_API_LLM_PROVIDER": "chatgpt", "HINDSIGHT_API_LLM_MODEL": "invented-small", "HINDSIGHT_API_LLM_MAX_CONCURRENT": "5",
                                               "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "onnx", "HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE": "russian",
                                               "HINDSIGHT_API_PORT": "8890"})
        self.assertEqual(step(named), "kept")
        self.assertEqual(len(written), 2, "a second run writes nothing")

    def test_only_the_partners_own_skills_stay_and_the_bundled_ones_are_moved_not_deleted(self):
        skills = Path(self.home.name) / "skills"
        for folder, name in (("software-development/debugging", "debugging"), ("autonomous-ai-agents/hermes-agent", "hermes-agent"), ("yovi/cabinet", "yovi-cabinet")):
            (skills / folder).mkdir(parents=True)
            (skills / folder / "SKILL.md").write_text(f"---{chr(10)}name: {name}{chr(10)}---{chr(10)}# {name}{chr(10)}", encoding="utf-8")
        # Before Hermes has copied anything there is nothing to move, only the marker to set.
        self.assertEqual(self.setup.own_skills_only({"hermes-agent"}), 0)
        self.assertTrue((Path(self.home.name) / ".no-bundled-skills").is_file())
        (skills / ".bundled_manifest").write_text(f"debugging:aaaa{chr(10)}hermes-agent:bbbb{chr(10)}", encoding="utf-8")
        self.assertEqual(self.setup.own_skills_only({"hermes-agent"}), 1)
        self.assertTrue((skills / ".archive" / "bundled" / "debugging" / "SKILL.md").is_file(), "moved, not deleted")
        self.assertFalse((skills / "software-development" / "debugging").exists())
        # The skill Hermes' own prompt points at stays, and so does the one the partner wrote.
        self.assertTrue((skills / "autonomous-ai-agents" / "hermes-agent" / "SKILL.md").is_file())
        self.assertTrue((skills / "yovi" / "cabinet" / "SKILL.md").is_file())
        self.assertEqual(self.setup.own_skills_only({"hermes-agent"}), 0, "a second run moves nothing")

    def test_the_search_key_follows_the_project_and_is_never_invented(self):
        project = {"PARTNER_MODEL_API_KEY": "invented-key", "PARTNER_OWNER_BOT_TOKEN": "1:invented", "PARTNER_OWNER_TELEGRAM_ID": "42"}
        # No key anywhere: none is written. The key is optional in Hermes, so this is not an error.
        self.assertNotIn("KEENABLE_API_KEY", self.setup.gateway_env(project))
        self.assertEqual(self.setup.gateway_env(dict(project, KEENABLE_API_KEY="invented-search-key"))["KEENABLE_API_KEY"], "invented-search-key")
        # A key already in the gateway's .env survives a setup run that has none in the project,
        # and the project's key replaces it when the owner swaps keys there.
        home_env = Path(self.home.name) / ".env"
        self.setup.write_env(home_env, {"KEENABLE_API_KEY": "earlier-search-key"})
        self.assertEqual(self.setup.gateway_env(project)["KEENABLE_API_KEY"], "earlier-search-key")
        self.assertEqual(self.setup.gateway_env(dict(project, KEENABLE_API_KEY="next-search-key"))["KEENABLE_API_KEY"], "next-search-key")
        self.setup.write_env(home_env, self.setup.gateway_env(dict(project, KEENABLE_API_KEY="next-search-key")))
        written = home_env.read_text(encoding="utf-8")
        self.assertEqual(written.count("KEENABLE_API_KEY="), 1)
        self.assertIn("KEENABLE_API_KEY=next-search-key", written)

    def test_the_identity_in_chat_is_the_partners_own_plus_how_he_talks_with_the_owner(self):
        self.setup.write_soul()
        soul = (Path(self.home.name) / "SOUL.md").read_text(encoding="utf-8")
        identity = (ROOT / "partner" / "identity.md").read_text(encoding="utf-8").strip()
        self.assertTrue(soul.startswith(identity))
        for heading in ("# Разговор с владельцем", "# Твоя тетрадь"):
            self.assertIn(heading, soul)
        self.assertNotIn("---\nname:", soul, "skill front matter is not part of who he is")
        self.assertLess(len(soul), 20000, "Hermes truncates a longer identity file")


class ChatCheck(unittest.TestCase):
    """The engineer's real-turn check must not touch the owner's memory or leave the gateway's secrets behind."""

    def setUp(self):
        self.check = load("owner_gateway_check_under_test", GATEWAY / "check.py")
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.live, self.home = Path(self.work.name) / "live", Path(self.work.name) / "copy"
        (self.live / "plugins" / "partner-desk").mkdir(parents=True); (self.live / "hindsight").mkdir(); self.home.mkdir()
        (self.live / "config.yaml").write_text("model:\n  default: invented\n", encoding="utf-8")
        (self.live / ".env").write_text("TELEGRAM_BOT_TOKEN=1:invented\n", encoding="utf-8")
        (self.live / "SOUL.md").write_text("# Digital AI Partner\n", encoding="utf-8")
        (self.live / "plugins" / "partner-desk" / "__init__.py").write_text("# plugin\n", encoding="utf-8")
        self.memory = {"mode": "local_external", "api_url": "http://127.0.0.1:9", "bank_id": "hermes", "recall_sync": True}
        (self.live / "hindsight" / "config.json").write_text(json.dumps(self.memory), encoding="utf-8")

    def test_the_turn_runs_on_a_copy_with_a_throwaway_memory_bank(self):
        returned = self.check.prepare(self.live, self.home, "check-invented")
        self.assertEqual(returned, self.memory)
        for name in ("config.yaml", ".env", "SOUL.md", "plugins/partner-desk/__init__.py"):
            self.assertEqual((self.home / name).read_bytes(), (self.live / name).read_bytes(), name)
        self.assertEqual(json.loads((self.home / "hindsight" / "config.json").read_text(encoding="utf-8")), dict(self.memory, bank_id="check-invented"))
        # The owner's own memory settings are read, never rewritten.
        self.assertEqual(json.loads((self.live / "hindsight" / "config.json").read_text(encoding="utf-8")), self.memory)
        # Sessions, logs and Hermes' own notes of the live home are not carried into the check.
        self.assertEqual(sorted(path.name for path in self.home.iterdir()), [".env", "SOUL.md", "config.yaml", "hindsight", "plugins"])

    def test_the_check_sees_the_partners_own_skills_and_not_the_archive(self):
        (self.live / ".no-bundled-skills").touch()
        (self.live / "skills" / "yovi" / "cabinet").mkdir(parents=True)
        (self.live / "skills" / "yovi" / "cabinet" / "SKILL.md").write_text("# cabinet", encoding="utf-8")
        (self.live / "skills" / ".archive" / "bundled" / "debugging").mkdir(parents=True)
        (self.live / "skills" / ".archive" / "bundled" / "debugging" / "SKILL.md").write_text("# debugging", encoding="utf-8")
        self.check.prepare(self.live, self.home, "check-invented")
        self.assertTrue((self.home / ".no-bundled-skills").is_file())
        self.assertTrue((self.home / "skills" / "yovi" / "cabinet" / "SKILL.md").is_file())
        self.assertFalse((self.home / "skills" / ".archive").exists())

    def test_another_route_is_tried_on_the_copy_and_never_written_to_the_live_home(self):
        import yaml

        before = (self.live / "config.yaml").read_bytes()
        self.check.prepare(self.live, self.home, "check-invented", "openai-codex:invented-gpt")
        tried = yaml.safe_load((self.home / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(tried["model"], {"default": "invented-gpt", "provider": "openai-codex", "base_url": "https://chatgpt.com/backend-api/codex"})
        self.assertEqual((self.live / "config.yaml").read_bytes(), before, "the chat itself keeps its route until setup changes it")

    def test_cleanup_removes_the_copy_and_says_what_it_could_not_remove(self):
        self.check.prepare(self.live, self.home, "check-invented")
        # Nothing listens at the memory address: the bank cannot be deleted, and that is reported.
        left = self.check.cleanup(self.home, self.memory, "check-invented")
        self.assertEqual(left, ["memory bank check-invented (delete it by hand)"])
        self.assertFalse(self.home.exists(), "the copy of the gateway's .env is gone with the folder")
        self.assertTrue((self.live / ".env").is_file(), "the live home is never removed")
        # Without a memory server configured there is nothing to delete and nothing to report.
        self.home.mkdir(); self.check.prepare(self.live, self.home, "check-other")
        self.assertEqual(self.check.cleanup(self.home, {}, "check-other"), [])

    def test_a_sign_in_renewed_during_the_check_goes_back_to_the_gateway(self):
        store = self.live / "auth.json"
        # No sign-in store: nothing to carry, nothing to return.
        self.assertIsNone(self.check.carry_auth(self.live, self.home))
        self.assertIsNone(self.check.return_auth(self.live, self.home, None))
        store.write_text('{"session": "first"}', encoding="utf-8")
        carried = self.check.carry_auth(self.live, self.home)
        self.assertEqual((self.home / "auth.json").read_bytes(), carried)
        # The turn changed nothing: the gateway's store is left exactly as it was.
        self.assertIsNone(self.check.return_auth(self.live, self.home, carried))
        self.assertEqual(store.read_text(encoding="utf-8"), '{"session": "first"}')
        self.assertFalse((self.home / "auth.json").exists(), "the copy of the sign-in never outlives the check")
        # The turn renewed the session: the gateway gets the renewed one, or its own would be dead.
        carried = self.check.carry_auth(self.live, self.home)
        (self.home / "auth.json").write_text('{"session": "renewed in the check"}', encoding="utf-8")
        self.assertIsNone(self.check.return_auth(self.live, self.home, carried))
        self.assertEqual(store.read_text(encoding="utf-8"), '{"session": "renewed in the check"}')
        self.assertEqual(sorted(path.name for path in self.live.iterdir() if path.name.startswith("auth")), ["auth.json"])
        # Both changed: the gateway's own store is not overwritten, and the engineer is told.
        carried = self.check.carry_auth(self.live, self.home)
        (self.home / "auth.json").write_text('{"session": "renewed in the check again"}', encoding="utf-8")
        store.write_text('{"session": "renewed by the gateway"}', encoding="utf-8")
        self.assertIn("npm run chat:login", self.check.return_auth(self.live, self.home, carried))
        self.assertEqual(store.read_text(encoding="utf-8"), '{"session": "renewed by the gateway"}')
        # And cleanup removes a sign-in copy that was never returned (a crash in between).
        self.check.carry_auth(self.live, self.home)
        self.check.cleanup(self.home, {}, "check-none")
        self.assertFalse(self.home.exists())


if __name__ == "__main__":
    unittest.main()
