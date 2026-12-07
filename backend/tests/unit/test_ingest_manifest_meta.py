"""Reading the corpus manifest must not change any embedded text (D-026).

Part 1 runs in every test run (our own text fixture). Part 2 is opt-in (marker
`corpus`, `make test-corpus`): it uses the real samples and the real embedding
cache, and FAILS (never skips) when they are missing. Both use only local
files, no network. The rule for documents already in the database (update
title and source_url only) is tested against a real Postgres in
tests/integration/test_ingest_cli.py.
"""

from pathlib import Path

import pytest

from app.config import get_settings
from app.corpus.manifest import MANIFEST_PATH, RAW_ROOT, ManifestEntry, read_manifest
from app.embedding.cache import DEFAULT_CACHE_PATH, EmbeddingCache
from app.ingestion.pipeline import embed_inputs, estimate, prepare_file
from app.ingestion.store import EmbedInputMode

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "text" / "ANC21LA073_pages_1-2.txt"
SAMPLES = ["ANC10FA064", "ANC15FA032", "ANC21LA073", "CEN23FA333", "ERA12FA007"]


def entry(number: str, path: str) -> ManifestEntry:
    return ManifestEntry(
        accident_number=number,
        title="CESSNA 208, N97HA, Fairbanks, AK",
        event_date="2021-08-16",
        source_url=(
            "https://data.ntsb.gov/carol-repgen/api/Aviation/ReportMain/"
            "GenerateNewestReport/103719/pdf"
        ),
        path=path,
        sha256="0" * 64,
        bytes=1,
        page_count=2,
        format="new_template",
        fatal=False,
        aircraft_count=1,
        group="new_template/non-fatal",
        selection_rank=0,
        reason="sample (already embedded)",
    )


@pytest.mark.parametrize("mode", ["with_context", "text_only"])
def test_manifest_metadata_changes_title_and_url_but_not_one_embedded_text(
    tmp_path: Path, mode: EmbedInputMode
) -> None:
    path = tmp_path / "ANC21LA073.txt"
    path.write_bytes(FIXTURE.read_bytes())
    before = prepare_file(path, path.read_bytes())
    meta = entry("ANC21LA073", "samples/ANC21LA073.pdf")
    after = prepare_file(path, path.read_bytes(), meta=meta)
    assert (after.doc.title, after.doc.source_url) == (meta.title, meta.source_url)
    assert after.doc.accident_number == before.doc.accident_number == "ANC21LA073"
    assert after.doc.content_hash == before.doc.content_hash
    assert len(embed_inputs(before, mode)) > 0  # equality below must not pass on empty lists
    assert embed_inputs(after, mode) == embed_inputs(before, mode)  # same text, same embed_hash


def test_a_manifest_row_for_another_accident_number_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "ANC21LA073.txt"
    path.write_bytes(FIXTURE.read_bytes())
    with pytest.raises(ValueError, match="CEN23FA333"):
        prepare_file(path, path.read_bytes(), meta=entry("CEN23FA333", "samples/X.pdf"))


@pytest.mark.corpus
def test_the_5_samples_need_0_new_texts_after_the_manifest_is_read() -> None:
    entries = {e.accident_number: e for e in read_manifest(MANIFEST_PATH)}
    assert set(SAMPLES) <= entries.keys(), "manifest.csv must list the 5 samples"
    mode = get_settings().embed_input
    cache = EmbeddingCache(DEFAULT_CACHE_PATH)
    print(f"\nembed_input = {mode}")  # shown by `make test-corpus` (pytest -s)
    print(f"{'sample':<12}{'unique texts':>13}{'cached':>8}{'to send':>9}")
    try:
        for number in SAMPLES:
            path = RAW_ROOT / entries[number].path
            assert path.is_file(), f"{path} is missing"  # fail loudly, never skip
            real = RAW_ROOT / "samples" / f"{number}.pdf"
            assert path.resolve() == real.resolve(), f"{number}: manifest points to {path}"
            prepared = prepare_file(path, path.read_bytes(), meta=entries[number])
            est = estimate(embed_inputs(prepared, mode), cache)
            print(f"{number:<12}{est.unique:>13}{est.cached:>8}{est.send:>9}")  # before asserting
            assert est.texts > 0, f"{number}: no chunks"
            assert est.send == 0, f"{number}: {est.send} new texts would be sent"
            assert est.cached == est.unique
    finally:
        cache.close()
