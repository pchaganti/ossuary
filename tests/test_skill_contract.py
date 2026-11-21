"""Contract test for the skill, the three agents and the SOP. No model, no network."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "state-aware-memory" / "SKILL.md"
SOP = ROOT / "sops" / "recall-before-edit.md"
AGENTS = ROOT / "agents"

TOOLS = ["record_claim", "recall_claims", "validate_claim", "supersede_claim", "get_obligations"]
STATES = ["VALID", "STALE", "REFUTED", "UNVERIFIABLE", "CONTRADICTED", "SUPERSEDED", "GONE", "QUARANTINED"]
BANNED = ["with caution", "treat it as current", "probably outdated"]
NEVER_CURRENT = ["SUPERSEDED", "QUARANTINED", "UNVERIFIABLE"]
NEGATION = re.compile(r"\b(not|never|no|only history|history only)\b", re.I)
CURRENT_CLAIM = re.compile(r"\b(as current|is current|usable as current|as fact)\b", re.I)
EXPECTED = {
    "archivist": {"record_claim", "recall_claims"},
    "auditor": {"validate_claim", "recall_claims", "get_obligations"},
    "investigator": {"recall_claims", "validate_claim", "record_claim", "supersede_claim", "fs_read"},
}


def table_rows(text):
    rows = {}
    for line in text.splitlines():
        m = re.match(r"\|\s*`([A-Z_]+)`\s*\|(.*)\|\s*$", line)
        if m:
            rows[m.group(1)] = m.group(2)
    return rows


class SkillContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SKILL.read_text(encoding="utf-8")
        cls.sop = SOP.read_text(encoding="utf-8")

    def test_frontmatter(self):
        m = re.match(r"---\nname: state-aware-memory\ndescription: (.+)\n---\n", self.text)
        self.assertIsNotNone(m, "frontmatter needs name and description")
        self.assertTrue(m.group(1).lower().startswith("use before"))

    def test_every_tool_named(self):
        for tool in TOOLS:
            self.assertIn(tool, self.text)

    def test_four_moments_precede_the_table(self):
        moments = self.text.split("## The four moments")[1].split("## What each state allows")[0]
        for tool in ["recall_claims", "validate_claim", "record_claim", "get_obligations"]:
            self.assertIn(tool, moments)

    def test_all_states_in_table(self):
        rows = table_rows(self.text)
        for state in STATES:
            self.assertIn(state, rows, f"state table has no row for {state}")
            self.assertTrue(rows[state].strip("| "), f"empty action for {state}")

    def test_only_valid_is_current(self):
        rows = table_rows(self.text)
        for state in STATES:
            if state == "VALID":
                continue
            self.assertFalse(
                CURRENT_CLAIM.search(rows[state]) and not NEGATION.search(rows[state]),
                f"{state} row reads as usable as current",
            )

    def test_never_current_states_in_all_prose(self):
        for name, text in (("skill", self.text), ("sop", self.sop)):
            for n, line in enumerate(text.splitlines(), 1):
                for state in NEVER_CURRENT:
                    if state in line and CURRENT_CLAIM.search(line):
                        self.assertRegex(line, NEGATION, f"{name}:{n} {state} described as current")

    def test_banned_phrases_absent(self):
        low = self.text.lower()
        for phrase in BANNED:
            self.assertNotIn(phrase, low)

    def test_no_blanket_record_advice(self):
        self.assertRegex(self.text, r"(?i)do not call `record_claim` for each file")

    def test_line_budget(self):
        self.assertLess(len(self.text.splitlines()), 200)

    def test_sop(self):
        self.assertIn("recall_claims", self.sop)
        self.assertIn("supersede_claim", self.sop)
        lines = self.sop.splitlines()
        self.assertLess(len(lines), 25)
        self.assertRegex(lines[-1], r"(?i)stop and report")
        self.assertRegex(lines[-1], r"(?i)working around the gate")


class AgentContract(unittest.TestCase):
    def load(self, name):
        return json.loads((AGENTS / f"{name}.json").read_text(encoding="utf-8"))

    def test_exactly_three_files(self):
        self.assertEqual(sorted(p.stem for p in AGENTS.glob("*.json")), sorted(EXPECTED))

    def test_shape_and_names(self):
        for name in EXPECTED:
            d = self.load(name)
            self.assertEqual(set(d), {"name", "description", "prompt", "tools"})
            self.assertEqual(d["name"], name)
            self.assertIn("state-aware-memory", d["prompt"])
            self.assertNotRegex(d["prompt"] + d["description"], r"[{}]", "unresolved placeholder")
            self.assertIn("disabled", d["prompt"])

    def test_tool_grants_match_the_table(self):
        for name, allowed in EXPECTED.items():
            granted = {t.rsplit("/", 1)[-1] for t in self.load(name)["tools"]}
            self.assertEqual(granted, allowed, name)

    def test_auditor_has_no_schedule_language(self):
        raw = (AGENTS / "auditor.json").read_text(encoding="utf-8").lower()
        for word in ("cron", "schedul", "nightly"):
            self.assertNotIn(word, raw)
        self.assertIn("person", raw)


if __name__ == "__main__":
    unittest.main()
