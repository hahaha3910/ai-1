import unittest

from lab.agents import (
    agent_aliases,
    classify_dispatch,
    display_name_aliases,
    normalize_alias,
    resolve_agent,
    validate_new_agent,
)
from lab.errors import ConflictError, ValidationError
from lab.models import Agent, DispatchMode, table_dicts
from tests.support import seeded_tabs


def seeded_agents() -> list[Agent]:
    return [Agent.from_dict(row) for row in table_dicts(seeded_tabs()["AGENTS"])]


class AliasTests(unittest.TestCase):
    def test_equivalent_aliases_normalize_the_same(self):
        for text in ("pickle-2", "Pickle-2", "피클 2", "피클2", " pickle 2 "):
            self.assertEqual(normalize_alias(text), "pickle2", text)

    def test_korean_names_transliterate(self):
        self.assertEqual(normalize_alias("부이 1"), "vooy1")
        self.assertEqual(normalize_alias("부이 (Vooy)"), "vooy")
        self.assertEqual(normalize_alias("ChatGPT (GPT 연구팀)"), "chatgpt")

    def test_display_name_parenthesis_alias(self):
        aliases = display_name_aliases("Pickle-2 (파트너 피클)")
        self.assertIn("pickle2", aliases)
        self.assertIn("pickle2", agent_aliases(seeded_agents()[2]))

    def test_resolve_by_id_alias_and_unknown(self):
        agents = seeded_agents()
        self.assertEqual(resolve_agent("pickle-2", agents).agent_id, "pickle-2")
        self.assertEqual(resolve_agent("피클 2", agents).agent_id, "pickle-2")
        self.assertEqual(resolve_agent("부이 1", agents).agent_id, "vooy-1")
        self.assertEqual(resolve_agent("ChatGPT", agents).agent_id, "chatgpt")
        self.assertIsNone(resolve_agent("nobody", agents))
        self.assertIsNone(resolve_agent("", agents))


class DispatchModeTests(unittest.TestCase):
    def test_modes_inferred_from_agent_rows(self):
        modes = {agent.agent_id: classify_dispatch(agent) for agent in seeded_agents()}
        self.assertIs(modes["pickle-1"], DispatchMode.AUTO)
        self.assertIs(modes["pickle-2"], DispatchMode.AUTO)
        self.assertIs(modes["vooy-1"], DispatchMode.AUTO)
        self.assertIs(modes["chatgpt"], DispatchMode.QUEUE_ONLY)
        self.assertIs(modes["vooy"], DispatchMode.UNCONNECTED)

    def test_connected_without_polling_is_queue_only(self):
        agent = Agent(agent_id="gpt", display_name="GPT", is_connected=True,
                      connection_type="Apps Script", notes="호출 시에만 응답")
        self.assertIs(classify_dispatch(agent), DispatchMode.QUEUE_ONLY)

    def test_disconnected_is_never_auto(self):
        agent = Agent(agent_id="x-1", display_name="X", is_connected=False,
                      capabilities="30분 자동 루틴")
        self.assertIs(classify_dispatch(agent), DispatchMode.UNCONNECTED)

    def test_explicit_auto_list_override(self):
        agents = seeded_agents()
        chatgpt = next(a for a in agents if a.agent_id == "chatgpt")
        pickle2 = next(a for a in agents if a.agent_id == "pickle-2")
        self.assertIs(classify_dispatch(chatgpt, ("pickle-2",)), DispatchMode.QUEUE_ONLY)
        self.assertIs(classify_dispatch(pickle2, ("pickle-2",)), DispatchMode.AUTO)


class RegistrationValidationTests(unittest.TestCase):
    def setUp(self):
        self.agents = seeded_agents()

    def base_payload(self, **overrides):
        payload = {
            "agent_id": "pickle-3",
            "display_name": "Pickle-3 (피클 3)",
            "role": "보조 연구원",
            "connection_type": "Google Drive/Sheets + 30분 자동 점검",
            "is_connected": "TRUE",
            "capabilities": "시트 읽기/쓰기",
            "notes": "신규 등록",
        }
        payload.update(overrides)
        return payload

    def test_valid_registration(self):
        agent = validate_new_agent(self.base_payload(), self.agents)
        self.assertEqual(agent.agent_id, "pickle-3")
        self.assertTrue(agent.is_connected)
        self.assertEqual(agent.to_row()[4], "TRUE")

    def test_duplicate_id_rejected(self):
        with self.assertRaises(ConflictError):
            validate_new_agent(self.base_payload(agent_id="pickle-2"), self.agents)

    def test_duplicate_alias_rejected(self):
        with self.assertRaises(ConflictError) as ctx:
            validate_new_agent(
                self.base_payload(agent_id="pkl-two", display_name="피클 2"), self.agents
            )
        self.assertIn("pickle-2", str(ctx.exception))

    def test_invalid_ids_rejected(self):
        for bad_id in ("Pickle 3", "-bad", "a", "pickle--3", "user", "ALL"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValidationError):
                    validate_new_agent(self.base_payload(agent_id=bad_id), self.agents)

    def test_missing_or_long_fields_rejected(self):
        with self.assertRaises(ValidationError):
            validate_new_agent(self.base_payload(display_name=""), self.agents)
        with self.assertRaises(ValidationError):
            validate_new_agent(self.base_payload(notes="x" * 501), self.agents)
        with self.assertRaises(ValidationError):
            validate_new_agent("not-a-dict", self.agents)

    def test_is_connected_parsing(self):
        agent = validate_new_agent(self.base_payload(is_connected="false"), self.agents)
        self.assertFalse(agent.is_connected)


if __name__ == "__main__":
    unittest.main()
