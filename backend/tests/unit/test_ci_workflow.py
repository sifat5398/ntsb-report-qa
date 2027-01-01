"""What CI may run (D-034, step 9): no key, no test set, no local-only tests.

tests/heldout.py and tests/netguard.py protect every pytest run. This file closes the
other way in: a CI step that runs something else."""

import re

from app.corpus.manifest import REPO_ROOT

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CI = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
SMOKE = "cd backend && env -u GEMINI_API_KEY -u GROQ_API_KEY uv run pytest -m eval_smoke -s"
# Every command, exactly. A new one needs a look: may it open a test set or use a key?
ALLOWED = {
    "cd backend && uv sync --python 3.12",
    "cd backend && uv run ruff check .",
    "cd backend && uv run ruff format --check .",
    "cd backend && uv run mypy",
    "cd backend && uv run pytest",
    "cd backend && uv run pytest -m integration",
    SMOKE,
    # The frontend job (D-035). --ignore-scripts: no package may run code at install.
    "cd frontend && npm ci --ignore-scripts",
    "cd frontend && npm run lint",
    "cd frontend && npm run typecheck",
    "cd frontend && npm test",
    "cd frontend && npm run build",
    "cd frontend && npm run test:build",
    # Step 7. The browser comes only from this command. --no: npx may not install a package.
    "cd frontend && npx --no playwright install --only-shell chromium",
    "cd frontend && npm run e2e",
}


def test_ci_runs_only_the_known_commands() -> None:
    assert [p.name for p in WORKFLOWS.iterdir()] == ["ci.yml"]
    # A multi-line `run: |` gives "|", which is not in the list, so it fails too.
    assert set(re.findall(r"\brun:\s*(.*)", CI)) == ALLOWED


def test_ci_uses_only_the_known_actions() -> None:
    uses = {u.split("@")[0] for u in re.findall(r"\buses:\s*(\S+)", CI)}
    assert uses == {"actions/checkout", "actions/setup-node", "astral-sh/setup-uv"}


def test_ci_has_no_secret_and_no_key() -> None:
    assert "secrets" not in CI
    assert not re.search(r"API_KEY\s*[:=]", CI)


def test_the_local_only_tests_are_not_selected_by_default() -> None:
    config = (REPO_ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    assert "-m 'not integration and not corpus and not held_out and not eval_smoke'" in config
    assert "-p netguard -p heldout" in config
