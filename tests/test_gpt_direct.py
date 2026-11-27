"""离线回归：python3 -I tests/test_gpt_direct.py
不启动平台/CLI、不读实例配置、不调用模型。抽取真实对接函数，外部服务用桩替代。
"""
import ast
import asyncio
from concurrent.futures import Future
from dataclasses import dataclass, replace
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def function(path, name, namespace, cls=None):
    tree = ast.parse((ROOT / path).read_text())
    nodes = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls).body if cls else tree.body
    node = next(n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    node.decorator_list = []
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[future, node], type_ignores=[])), path, "exec"), namespace)
    return namespace[name]


def package(name, **attrs):
    mod = ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


class DirectModeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

        def write(path, text):
            fut = Future()
            try:
                path.write_text(text)
                fut.set_result(None)
            except OSError as e:
                fut.set_exception(e)
            return fut

        self.diskq = SimpleNamespace(rewrite_wait=Mock(side_effect=write))
        instance = package("core.instance", DATA=self.folder,
                           is_gpt_model=function("core/instance.py", "is_gpt_model", {}))
        self.convo = package("convo")
        self.workdev = SimpleNamespace(note=lambda sid: "existing context")
        modules = {"core": package("core", diskq=self.diskq), "core.instance": instance, "convo": self.convo,
                   "remote": package("remote", workdev=self.workdev),
                   "family": package("family", subsessions=SimpleNamespace(take_note=lambda sid: ""),
                                     channels=SimpleNamespace(FILE=None))}
        self.patch = patch.dict(sys.modules, modules)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.mode = self.load()
        self.convo.gpt_direct = self.mode
        self.driver = SimpleNamespace(session_id="one", model="gpt-test", task_profile=None,
                                      blocked="", deny_all=False, wake_lost=None, block=Mock())
        self.inp = {"hook_event_name": "UserPromptSubmit"}

    def load(self):
        spec = importlib.util.spec_from_file_location("test_direct", ROOT / "convo/gpt_direct.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_default_off(self):
        self.assertFalse(self.mode.enabled("one"))
        self.assertEqual(self.mode.note(self.driver, self.inp), "")
        self.diskq.rewrite_wait.assert_not_called()

    def test_enabled_gpt_and_disabled_again(self):
        self.mode.remember("one", True).result()
        self.assertEqual(self.mode.note(self.driver, self.inp), self.mode.PROMPT)
        self.mode.remember("one", False).result()
        self.assertEqual(self.mode.note(self.driver, self.inp), "")

    def test_running_model_not_account_or_display(self):
        self.mode.remember("one", True).result()
        self.driver.account = "gpt-account"
        self.driver.display_model = "gpt-test"
        for model in (None, "claude-test", "deepseek-test", "glm-test"):
            with self.subTest(model=model):
                self.driver.model = model
                self.assertEqual(self.mode.note(self.driver, self.inp), "")
        self.driver.model = "gpt-test-fast"
        self.assertEqual(self.mode.note(self.driver, self.inp), self.mode.PROMPT)

    def test_session_isolation_and_restart(self):
        self.mode.remember("one", True).result()
        restored = self.load()
        self.assertTrue(restored.enabled("one"))
        self.assertFalse(restored.enabled("two"))
        self.mode.remember("one", False).result()
        self.assertFalse(self.load().enabled("one"))

    def test_invalid_saved_state_does_not_break_chat(self):
        for text in ('{broken', 'null', '{"one": false}', '[123]'):
            with self.subTest(text=text), patch('builtins.print'):
                self.mode.FILE.write_text(text)
                self.assertFalse(self.load().enabled("one"))

    def test_new_session_default_and_first_message_order(self):
        tree = ast.parse((ROOT / 'convo/routes.py').read_text())
        schema = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'NewSession')
        field = next(n for n in schema.body if isinstance(n, ast.AnnAssign) and n.target.id == 'gptDirect')
        self.assertIs(field.value.value, False)
        birth = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Birth')
        run = next(n for n in birth.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'run')
        calls = [n for n in ast.walk(run) if isinstance(n, ast.Call)]
        save = next(n for n in calls if isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == 'gpt_direct' and n.func.attr == 'remember')
        launch = next(n for n in calls if isinstance(n.func, ast.Name) and n.func.id == 'new_driver')
        self.assertLess(save.lineno, launch.lineno)

    def test_skip_other_events_agents_and_workflows(self):
        self.mode.remember("one", True).result()
        for ev in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PreCompact"):
            self.assertEqual(self.mode.note(self.driver, {"hook_event_name": ev}), "")
        self.assertEqual(self.mode.note(self.driver, {**self.inp, "agent_id": "sub"}), "")
        self.driver.task_profile = {}
        self.assertEqual(self.mode.note(self.driver, self.inp), "")

    async def test_guard_preserves_other_notes_and_blocks(self):
        guard = function("convo/chat.py", "_guard",
                         {"asyncio": asyncio, "Driver": SimpleNamespace(on_guard=None, on_name=None)}, "Driver")
        self.mode.remember("one", True).result()
        result = await guard(self.driver, self.inp, None, None)
        text = result["hookSpecificOutput"]["additionalContext"]
        self.assertIn(self.mode.PROMPT, text)
        self.assertIn("existing context", text)
        self.mode.remember("one", False).result()
        result = await guard(self.driver, self.inp, None, None)
        self.assertEqual(result["hookSpecificOutput"]["additionalContext"], "existing context")
        self.driver.blocked = "quota block"
        result = await guard(self.driver, self.inp, None, None)
        self.assertFalse(result["continue_"])
        self.assertNotIn("hookSpecificOutput", result)
        self.driver.blocked, self.driver.deny_all = "", True
        result = await guard(self.driver, {"hook_event_name": "PreToolUse"}, None, None)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    async def test_persona_hooks_unchanged(self):
        @dataclass
        class Options:
            extra_args: dict
        hooks = {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "custom-hook"}]}]}
        self.convo.personas = SimpleNamespace(launch_hooks=lambda sid: hooks)
        self.driver.qun = False
        self.driver.options = Options({"settings": json.dumps({"env": {"KEEP": "yes"}})})
        merge = function("convo/chat.py", "_persona_hooks",
                         {"asyncio": asyncio, "json": json, "replace": replace}, "Driver")
        self.mode.remember("one", True).result()
        await merge(self.driver)
        settings = json.loads(self.driver.options.extra_args["settings"])
        self.assertEqual(settings, {"env": {"KEEP": "yes"}, "hooks": hooks})

    async def test_endpoint_checks_access_and_persists(self):
        tab = SimpleNamespace(sid="one", brief=lambda: {"gptDirect": self.mode.enabled("one")})
        used = Mock(return_value=tab)
        published = Mock()
        async def saved(fut, what):
            await asyncio.wrap_future(fut)
        endpoint = function("convo/routes.py", "set_gpt_direct",
                            {"Depends": lambda x: None, "who": None, "used_tab": used,
                             "saved": saved, "publish": published, "gpt_direct": self.mode})
        self.assertEqual(await endpoint("tab", SimpleNamespace(on=True), "owner"), {"gptDirect": True})
        used.assert_called_once_with("tab", "owner")
        published.assert_called_once_with(tab)
        used.side_effect = PermissionError("not owner")
        with self.assertRaises(PermissionError):
            await endpoint("tab", SimpleNamespace(on=False), "other")
        self.assertTrue(self.mode.enabled("one"))


if __name__ == "__main__":
    unittest.main()
