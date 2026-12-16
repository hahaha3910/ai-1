"""Public-repository guard: no secrets, emails, phone numbers or long opaque ids."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "state", ".pytest_cache"}

PATTERNS = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "google_api_key": re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    "github_token": re.compile(r"(?:ghp_|gho_|ghs_|github_pat_)[0-9A-Za-z_]{20,}"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "korean_phone": re.compile(r"\b01[016789][\-\s.]?\d{3,4}[\-\s.]?\d{4}\b"),
    "long_opaque_token": re.compile(r"\b[A-Za-z0-9_\-]{40,}\b"),
}


def iter_repo_files():
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(REPO_ROOT).parts):
            continue
        if path.suffix in {".pyc", ".png", ".jpg", ".pdf"}:
            continue
        yield path


class RepositorySecretScanTests(unittest.TestCase):
    def test_no_secret_like_values_in_tracked_text_files(self):
        findings = []
        for path in iter_repo_files():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for name, pattern in PATTERNS.items():
                for match in pattern.finditer(text):
                    token = match.group(0)
                    # Ignore long lowercase snake_case identifiers (e.g. test method names).
                    if name == "long_opaque_token" and "_" in token and token == token.lower():
                        continue
                    findings.append(f"{path.relative_to(REPO_ROOT)}: {name}: {token[:20]!r}")
        self.assertEqual(findings, [], "\n".join(findings))

    def test_env_file_is_not_tracked(self):
        for path in iter_repo_files():
            self.assertNotEqual(path.name, ".env", ".env must never be committed")


if __name__ == "__main__":
    unittest.main()
