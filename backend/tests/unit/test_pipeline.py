from pathlib import Path

import pytest

from app.embedding.cache import EmbeddingCache, text_hash
from app.embedding.gemini import plan_batches
from app.ingestion.parser import ParseError
from app.ingestion.pipeline import (
    accident_number_from_name,
    estimate,
    find_files,
    prepare_file,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ANC21LA073.pdf", "ANC21LA073"),
        ("cen23fa333.pdf", "CEN23FA333"),
        ("ERA12FA007A.pdf", "ERA12FA007A"),
        ("report.pdf", None),
        ("ANC21LA073_final.pdf", None),
    ],
)
def test_accident_number_from_file_name(name: str, expected: str | None) -> None:
    assert accident_number_from_name(Path(name)) == expected


def test_find_files_takes_supported_files_sorted_and_recursive(tmp_path: Path) -> None:
    for name in ["b.pdf", "a.txt", "notes.md", "photo.jpg", "sub/c.TXT"]:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x")
    found = [p.relative_to(tmp_path).as_posix() for p in find_files([tmp_path])]
    assert found == ["a.txt", "b.pdf", "notes.md", "sub/c.TXT"]


def test_find_files_keeps_explicit_files_once(tmp_path: Path) -> None:
    f = tmp_path / "x.txt"
    f.write_text("x")
    assert find_files([f, f, tmp_path]) == [f]


def test_prepare_file_makes_both_presets_and_uses_markdown_headings() -> None:
    data = b"# Weather\n\nVisual conditions prevailed.\n\n# Wreckage\n\nThe wing separated."
    prepared = prepare_file(Path("ANC21LA073.md"), data)
    assert set(prepared.chunks) == {"small", "large"}
    assert [c.section for c in prepared.chunks["small"]] == ["Weather", "Wreckage"]
    assert prepared.doc.accident_number == "ANC21LA073"
    assert prepared.doc.title == "ANC21LA073"


def test_prepare_file_rejects_a_file_with_only_headings() -> None:
    with pytest.raises(ParseError, match="nothing to index"):
        prepare_file(Path("x.md"), b"# One\n\n# Two\n")


def test_estimate_counts_requests_tokens_and_skips_cache_and_duplicates(tmp_path: Path) -> None:
    texts = ["a" * 3000] * 2 + [f"text {i} " * 100 for i in range(150)]
    cache = EmbeddingCache(tmp_path / "c.sqlite")
    cache.put_many("gemini-embedding-001", 768, "RETRIEVAL_DOCUMENT", {text_hash(texts[2]): [1.0]})
    est = estimate(texts, cache)
    to_send = list(dict.fromkeys(texts))[:1] + list(dict.fromkeys(texts))[2:]
    assert (est.texts, est.unique, est.cached) == (152, 151, 1)
    assert est.requests == len(plan_batches(to_send))
    assert est.chars == sum(len(t) for t in to_send)
    assert est.tokens_measured == round(est.chars / 4.2)
    assert est.tokens_limiter > est.tokens_measured  # the limiter overestimates on purpose


def test_estimate_counts_one_request_per_store_batch_at_least() -> None:
    texts = [f"chunk {i}" for i in range(10)]
    assert estimate(texts, batch_size=100).requests == 1
    assert estimate(texts, batch_size=2).requests == 5
    # a text repeated in a later store batch is already cached by then: no new request
    assert estimate(["a", "b", "a", "a"], batch_size=2).requests == 1


def test_estimate_of_nothing_is_zero() -> None:
    est = estimate([])
    assert (est.requests, est.chars, est.tokens_limiter) == (0, 0, 0)
