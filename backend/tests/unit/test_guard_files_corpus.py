"""The file guard on the real reports (D-034, step 6). Local files only: no database, no
model call. FAILS (never skips) when a report is missing."""

import hashlib
import json
from dataclasses import asdict

import pytest

from app.config import Settings
from app.corpus.manifest import MANIFEST_PATH, RAW_ROOT, read_manifest
from app.guardrails.files import check_file
from app.ingestion.pipeline import PreparedFile, embed_inputs, prepare_file

pytestmark = pytest.mark.corpus
SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]


def digest(prepared: PreparedFile) -> str:
    """Every field of every chunk, the document fields and the exact embedding inputs."""
    chunks = {k: [asdict(c) for c in v] for k, v in prepared.chunks.items()}
    inputs = embed_inputs(prepared, "with_context")
    data = json.dumps([asdict(prepared.doc), chunks, inputs], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def test_the_24_ingested_reports_are_accepted_and_unchanged() -> None:
    entries = read_manifest(MANIFEST_PATH)
    assert len(entries) == 24
    for e in entries:
        path = RAW_ROOT / e.path
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == e.sha256
        result = check_file(path.name, data, SETTINGS)
        assert result.code == "accepted" and result.prepared is not None, path.name
        before, after = digest(prepare_file(path, data)), digest(result.prepared)
        print(f"{path.name:16} accepted {result.prepared.doc.page_count:3} pages "
              f"{result.embedding_texts:3} texts {result.seconds:4.1f} s "
              f"{before[:12]} {after[:12]}")  # fmt: skip
        assert before == after, path.name


@pytest.mark.parametrize("number", ["CEN13FA259", "MIA08CA087"])
def test_two_reports_left_out_of_the_corpus(number: str) -> None:
    """They were left out only because their group was full, so the guard accepts them."""
    path = RAW_ROOT / "corpus" / f"{number}.pdf"
    result = check_file(path.name, path.read_bytes(), SETTINGS)
    print(f"{number}: {result.code} {result.embedding_texts} texts")
    assert result.code == "accepted"
