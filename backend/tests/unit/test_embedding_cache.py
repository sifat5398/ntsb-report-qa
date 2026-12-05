from pathlib import Path

import pytest

from app.embedding.base import Embedder, EmbeddingError
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.fake import FakeEmbedder


@pytest.fixture
def cache(tmp_path: Path) -> EmbeddingCache:
    return EmbeddingCache(tmp_path / "cache.sqlite")


def test_second_run_costs_zero_requests(tmp_path: Path) -> None:
    path = tmp_path / "cache.sqlite"
    texts = ["engine lost power", "icing in cloud", "fuel exhaustion"]

    first_fake = FakeEmbedder()
    first = Embedder(CachedEmbedder(first_fake, EmbeddingCache(path))).embed_documents(texts)

    second_fake = FakeEmbedder()  # a new process: only the file on disk is shared
    cached = CachedEmbedder(second_fake, EmbeddingCache(path))
    second = Embedder(cached).embed_documents(texts)

    assert first_fake.requests == 1
    assert second_fake.requests == 0
    assert (cached.hits, cached.misses) == (3, 0)
    assert second == first


def test_only_missing_texts_are_sent(cache: EmbeddingCache) -> None:
    fake = FakeEmbedder()
    cached = CachedEmbedder(fake, cache)
    cached.embed_raw(["a", "b"], "RETRIEVAL_DOCUMENT")
    cached.embed_raw(["a", "b", "c"], "RETRIEVAL_DOCUMENT")
    assert (fake.requests, fake.texts_embedded) == (2, 3)


def test_duplicate_texts_in_one_call_are_sent_once(cache: EmbeddingCache) -> None:
    fake = FakeEmbedder()
    out = CachedEmbedder(fake, cache).embed_raw(["a", "b", "a"], "RETRIEVAL_DOCUMENT")
    assert fake.texts_embedded == 2
    assert out[0] == out[2]


def test_task_type_model_and_dimensions_are_separate_keys(cache: EmbeddingCache) -> None:
    fake = FakeEmbedder(dimensions=8)
    CachedEmbedder(fake, cache).embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    CachedEmbedder(fake, cache).embed_raw(["a"], "RETRIEVAL_QUERY")
    CachedEmbedder(FakeEmbedder(dimensions=4), cache).embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    other_model = FakeEmbedder(dimensions=8)
    other_model.model = "another-model"
    CachedEmbedder(other_model, cache).embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    assert cache.count() == 4


def test_cache_stores_raw_vectors_not_normalized(cache: EmbeddingCache) -> None:
    fake = FakeEmbedder(dimensions=8)
    raw = fake.embed_raw(["a"], "RETRIEVAL_DOCUMENT")[0]
    Embedder(CachedEmbedder(fake, cache)).embed_documents(["a"])
    (h,) = cache.get_many("fake-embedding", 8, "RETRIEVAL_DOCUMENT", [_hash("a")]).values()
    assert h == pytest.approx(raw, rel=1e-6)  # float32 precision


def test_failed_call_stores_nothing(cache: EmbeddingCache) -> None:
    cached = CachedEmbedder(FakeEmbedder(fail_after_requests=0), cache)
    with pytest.raises(EmbeddingError):
        cached.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    assert cache.count() == 0


def _hash(text: str) -> str:
    from app.embedding.cache import text_hash

    return text_hash(text)
