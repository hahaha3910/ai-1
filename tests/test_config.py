import os
import tempfile
import unittest
from pathlib import Path

from lab.config import (
    DEFAULT_HOST,
    DEFAULT_MAX_DEBATE_ROUNDS,
    DEFAULT_PORT,
    DEFAULT_REFRESH_SECONDS,
    DEFAULT_WATCH_TABS,
    LabConfig,
    load_env_file,
    read_env_file,
)
from lab.errors import ConfigError
from lab.server import build_store

REPO_ROOT = Path(__file__).resolve().parents[1]


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        config = LabConfig.from_env({})
        self.assertIsNone(config.sheet_id)
        self.assertEqual(config.host, DEFAULT_HOST)
        self.assertEqual(config.host, "127.0.0.1")
        self.assertEqual(config.port, DEFAULT_PORT)
        self.assertEqual(config.refresh_seconds, DEFAULT_REFRESH_SECONDS)
        self.assertEqual(config.refresh_seconds, 30.0)
        self.assertEqual(config.max_debate_rounds, DEFAULT_MAX_DEBATE_ROUNDS)
        self.assertEqual(config.max_debate_rounds, 3)
        self.assertEqual(config.watch_tabs, DEFAULT_WATCH_TABS)
        self.assertIsNone(config.api_token)
        self.assertTrue(config.is_loopback())

    def test_env_overrides(self):
        config = LabConfig.from_env({
            "AI_LAB_SHEET_ID": "example-sheet-id",
            "AI_LAB_AGENT_ID": "pickle-2",
            "AI_LAB_HOST": "127.0.0.1",
            "AI_LAB_PORT": "9100",
            "AI_LAB_REFRESH_SECONDS": "45",
            "AI_LAB_MAX_DEBATE_ROUNDS": "2",
            "AI_LAB_STATE_DIR": "tmp-state",
            "AI_LAB_WATCH_TABS": "agents, task",
            "AI_LAB_AUTO_AGENT_IDS": "pickle-1, pickle-2",
            "AI_LAB_GOG_BINARY": "/usr/local/bin/gog",
        })
        self.assertEqual(config.sheet_id, "example-sheet-id")
        self.assertEqual(config.agent_id, "pickle-2")
        self.assertEqual(config.port, 9100)
        self.assertEqual(config.refresh_seconds, 45.0)
        self.assertEqual(config.max_debate_rounds, 2)
        self.assertEqual(config.state_dir, "tmp-state")
        self.assertEqual(config.watch_tabs, ("AGENTS", "TASK"))
        self.assertEqual(config.auto_agent_ids, ("pickle-1", "pickle-2"))
        self.assertEqual(config.gog_binary, "/usr/local/bin/gog")

    def test_invalid_values_rejected(self):
        with self.assertRaises(ConfigError):
            LabConfig.from_env({"AI_LAB_PORT": "not-a-number"})
        with self.assertRaises(ConfigError):
            LabConfig.from_env({"AI_LAB_PORT": "70000"})
        with self.assertRaises(ConfigError):
            LabConfig.from_env({"AI_LAB_REFRESH_SECONDS": "0.1"})
        with self.assertRaises(ConfigError):
            LabConfig.from_env({"AI_LAB_MAX_DEBATE_ROUNDS": "0"})

    def test_binding_safety(self):
        with self.assertRaises(ConfigError):
            LabConfig.from_env({"AI_LAB_HOST": "0.0.0.0"}).validate_binding()
        config = LabConfig.from_env({"AI_LAB_HOST": "0.0.0.0", "AI_LAB_API_TOKEN": "some-token"})
        self.assertFalse(config.is_loopback())
        self.assertIs(config.validate_binding(), config)
        self.assertTrue(LabConfig.from_env({}).validate_binding().is_loopback())


class EnvFileTests(unittest.TestCase):
    def test_read_and_load_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# comment\nAI_LAB_SHEET_ID=example-sheet-id\n"
                "export AI_LAB_PORT=9001\n"
                'AI_LAB_API_TOKEN="quoted token"\n'
                "AI_LAB_AGENT_ID='pickle-2'\nnot a pair\n",
                encoding="utf-8",
            )
            parsed = read_env_file(path)
            self.assertEqual(parsed["AI_LAB_SHEET_ID"], "example-sheet-id")
            self.assertEqual(parsed["AI_LAB_PORT"], "9001")
            self.assertEqual(parsed["AI_LAB_API_TOKEN"], "quoted token")
            self.assertEqual(parsed["AI_LAB_AGENT_ID"], "pickle-2")

            environ = {"AI_LAB_PORT": "8787"}
            load_env_file(path, environ)
            self.assertEqual(environ["AI_LAB_PORT"], "8787")  # existing value not overridden
            self.assertEqual(environ["AI_LAB_SHEET_ID"], "example-sheet-id")

            missing = read_env_file(Path(tmp) / "missing.env")
            self.assertEqual(missing, {})

    def test_env_example_has_only_placeholders(self):
        example = REPO_ROOT / ".env.example"
        self.assertTrue(example.exists())
        values = read_env_file(example)
        self.assertIn("AI_LAB_SHEET_ID", values)
        self.assertEqual(values["AI_LAB_SHEET_ID"], "your-spreadsheet-id-here")
        self.assertEqual(values["AI_LAB_HOST"], "127.0.0.1")
        self.assertEqual(values["AI_LAB_PORT"], "8787")
        self.assertEqual(values["AI_LAB_REFRESH_SECONDS"], "30")
        self.assertEqual(values["AI_LAB_MAX_DEBATE_ROUNDS"], "3")

    def test_gitignore_covers_private_files(self):
        lines = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".env", lines)
        self.assertIn("!.env.example", lines)
        self.assertIn("state/", lines)


class StoreFactoryTests(unittest.TestCase):
    def test_missing_sheet_id_without_demo_raises(self):
        config = LabConfig.from_env({})
        with self.assertRaises(ConfigError):
            build_store(config)

    def test_demo_store_uses_memory(self):
        config = LabConfig.from_env({})
        store = build_store(config, demo=True)
        state = store.state()
        self.assertTrue(state["loaded"])
        self.assertEqual(state["summary"]["agents"], 3)
        self.assertEqual(state["summary"]["messages"], 1)


if __name__ == "__main__":
    unittest.main()
