"""The files that decide how the live backend runs (D-036, step 4)."""

import json
import re

from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.evaluation.final_eval import FREEZE_PATH


def _code(name: str) -> str:
    """The file without comments."""
    text = (REPO_ROOT / name).read_text(encoding="utf-8")
    return re.sub(r"(?m)(^|\s)#.*$", "", text)


DOCKERFILE, IGNORE, RENDER = _code("Dockerfile"), _code(".dockerignore"), _code("render.yaml")
VARIABLES = dict(re.findall(r"- key: (\w+)\s+((?:value|sync): .+)", RENDER))


def test_the_start_command() -> None:
    (command,) = re.findall(r"^CMD (.+)$", DOCKERFILE, re.M)
    line = json.loads(command)[-1]
    for needed in ("--workers 1 ", "--no-proxy-headers", "--no-access-log", "${PORT:-8000}"):
        assert needed in line
    assert "forwarded-allow-ips" not in line and "--reload" not in line
    assert re.search(r"^USER app$", DOCKERFILE, re.M)  # not root


def test_only_named_files_reach_the_image() -> None:
    lines = IGNORE.split()
    assert lines[0] == "*"
    assert [x for x in lines if x.startswith("!")] == [
        "!backend/pyproject.toml", "!backend/uv.lock", "!backend/app", "!data/corpus/manifest.csv",
    ]  # fmt: skip
    assert "**/.env" in lines
    copied = re.findall(r"^COPY (?!--from)(.+) \S+$", DOCKERFILE, re.M)
    assert " ".join(copied).split() == [
        "backend/pyproject.toml", "backend/uv.lock", "backend/app", "data/corpus/manifest.csv",
    ]  # fmt: skip


def test_render_asks_for_every_secret_and_the_file_has_none() -> None:
    asked = {name for name, value in VARIABLES.items() if value == "sync: false"}
    assert asked == {"GEMINI_API_KEY", "DATABASE_URL", "CORS_ALLOWED_ORIGINS"}
    assert RENDER.count("- key:") == len(VARIABLES) == 6
    assert not re.search(r"AIza|AQ\.|postgres(ql)?://|GROQ", RENDER)


def test_render_settings() -> None:
    for line in ("plan: free", "region: frankfurt", "healthCheckPath: /healthz",
                 "autoDeployTrigger: checksPass", "dockerfilePath: ./Dockerfile"):  # fmt: skip
        assert re.search(rf"^\s+{re.escape(line)}\s*$", RENDER, re.M), line
    measured = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))["answer"]["model"]
    assert VARIABLES["ANSWER_MODEL"] == f"value: {measured}"
    assert VARIABLES["TRUSTED_PROXY"] == 'value: "false"'
    assert VARIABLES["CLOUDFLARE_CLIENT_IP"] == 'value: "true"'


def test_render_changes_no_limit_that_the_page_shows() -> None:
    """ "How it works" shows the defaults in config.py (test_page_data.py)."""
    assert {name.lower() for name in VARIABLES} <= set(Settings.model_fields)
    assert not [name for name in VARIABLES if name.startswith(("ASK_", "RATE_"))]
