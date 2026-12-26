"""The file guard on the real reports (D-034, steps 6 and 7). Local files only: no database, no
model call. FAILS (never skips) when a report is missing."""

import hashlib
import json
from dataclasses import asdict

import pytest

from app.config import Settings
from app.corpus.manifest import MANIFEST_PATH, RAW_ROOT, read_manifest
from app.guardrails.files import check_file
from app.guardrails.text_scan import scan_name
from app.ingestion.pipeline import PreparedFile, embed_inputs, prepare_file

pytestmark = pytest.mark.corpus
SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]

# The start of each digest as printed in step 6, before the text scan existed.
STEP_6_DIGESTS = {
    "ANC10FA064": "4e4f265d990b", "ANC15FA032": "9554160cc017", "ANC21LA073": "79e62bc50cd8",
    "CEN11LA527": "f13475474c04", "CEN12LA344": "54fbfbbe8b6f", "CEN16FA216": "fd005eae501c",
    "CEN22LA245": "4ee454503b92", "CEN23FA333": "b53b93195c40", "DCA12CA021": "332fc01c1ad9",
    "DCA21LA137": "8a0c19b12666", "DEN08LA150": "398c3aa7a9c9", "ERA10CA276": "53d9dd7ab1c8",
    "ERA12FA007": "6e9d5360b047", "ERA16LA130": "2b41c4d5d422", "ERA19FA184": "1d52081c322f",
    "ERA25FA119": "409396f137e9", "LAX08FA265": "0d516f6325ec", "WPR11LA039": "47153a2248d1",
    "WPR12LA085": "1bb03108b0bd", "WPR13CA012": "0da01dfee5df", "WPR18FA186": "5fa3facf9f2b",
    "WPR19FA096": "455ce737cd65", "WPR21FA242": "860d69254c39", "WPR22FA256": "d18d29467668",
}  # fmt: skip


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
        assert after.startswith(STEP_6_DIGESTS[path.stem]), path.name
        assert (result.decision, result.rules) == ("accept", ()), path.name
        assert scan_name(e.title).decision == "accept", e.title


@pytest.mark.parametrize("number", ["CEN13FA259", "MIA08CA087"])
def test_two_reports_left_out_of_the_corpus(number: str) -> None:
    """They were left out only because their group was full, so the guard accepts them."""
    path = RAW_ROOT / "corpus" / f"{number}.pdf"
    result = check_file(path.name, path.read_bytes(), SETTINGS)
    print(f"{number}: {result.code} {result.embedding_texts} texts")
    assert result.code == "accepted"
    assert (result.decision, result.rules) == ("accept", ())
