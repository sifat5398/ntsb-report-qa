"""The file with the 24 reports for a fresh clone (D-037): only the named file is accepted."""

import io
import json
import tarfile
from pathlib import Path

import httpx
import pytest

from app.corpus.manifest import REPO_ROOT, read_manifest
from app.db import reports
from app.db.deploy import DeployError, sha256

CONTENT = reports.archive({"meta.json": b"{}", "documents.copy": b"d", "chunks.copy": b"c"})
FACTS = {"url": "https://files.example/f", "sha256": sha256(CONTENT), "bytes": len(CONTENT)}


def client(content: bytes, status: int = 200) -> httpx.Client:
    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.host == "files.example":  # GitHub also answers with a redirect
            return httpx.Response(302, headers={"Location": "https://storage.example/f"})
        return httpx.Response(status, content=content)

    return httpx.Client(transport=httpx.MockTransport(reply), follow_redirects=True)


def test_downloaded_once_and_then_taken_from_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "cache"
    assert reports.get(FACTS, folder, client(CONTENT)) == CONTENT
    assert reports.get(FACTS, folder, client(b"", 500)) == CONTENT
    (folder / reports.NAME).write_bytes(b"broken")
    assert reports.get(FACTS, folder, client(CONTENT)) == CONTENT


@pytest.mark.parametrize("wrong", [CONTENT[:-1], CONTENT + b"x", b"<html>", b""])
def test_any_other_file_is_refused_and_not_kept(tmp_path: Path, wrong: bytes) -> None:
    with pytest.raises(DeployError, match="sha256"):
        reports.get(FACTS, tmp_path, client(wrong))
    assert list(tmp_path.iterdir()) == []


def test_the_check_before_an_upload(tmp_path: Path) -> None:
    with pytest.raises(DeployError, match="is missing. Run: make reports-pack"):
        reports.packed(tmp_path, FACTS)
    (tmp_path / reports.NAME).write_bytes(CONTENT[:-1])
    with pytest.raises(DeployError, match="sha256"):
        reports.packed(tmp_path, FACTS)
    (tmp_path / reports.NAME).write_bytes(CONTENT)
    assert reports.packed(tmp_path, FACTS) == tmp_path / reports.NAME


def test_a_missing_release_is_a_clear_message(tmp_path: Path) -> None:
    with pytest.raises(DeployError, match="HTTP 404"):
        reports.get(FACTS, tmp_path, client(b"", 404))


def test_the_archive_has_no_date_and_no_user_name() -> None:
    with tarfile.open(fileobj=io.BytesIO(CONTENT)) as tar:
        for member in tar:
            assert (member.mtime, member.uname, member.uid) == (0, "", 0)


def test_the_committed_facts_fit_the_repo() -> None:
    facts = json.loads(reports.DATASET.read_text(encoding="utf-8"))
    assert facts["url"] == reports.URL
    assert facts["rows"]["documents"] == len(read_manifest(REPO_ROOT / "data/corpus/manifest.csv"))
    assert len(facts["sha256"]) == 64


def test_the_notice_has_the_credit_and_the_source() -> None:
    assert "Courtesy: National Transportation Safety Board" in reports.NOTICE
    assert "https://www.ntsb.gov/about/Policies" in reports.NOTICE


def test_the_example_settings_name_the_measured_model() -> None:
    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    render = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    model = next(x for x in example.splitlines() if x.startswith("ANSWER_MODEL=")).split("=")[1]
    assert model and f"value: {model}\n" in render
