import math

import pytest

from app.embedding.base import Embedder, EmbeddingError, normalize
from app.embedding.fake import FakeEmbedder


def norm(v: list[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


def test_normalize_gives_unit_length_and_keeps_direction() -> None:
    v = normalize([3.0, 4.0])
    assert v == pytest.approx([0.6, 0.8])


@pytest.mark.parametrize("bad", [[0.0, 0.0], [float("nan"), 1.0], [float("inf"), 1.0]])
def test_normalize_rejects_zero_and_non_finite(bad: list[float]) -> None:
    with pytest.raises(EmbeddingError):
        normalize(bad)


def test_fake_raw_vectors_are_deterministic_and_not_unit_length() -> None:
    a, b = FakeEmbedder(), FakeEmbedder()
    va = a.embed_raw(["engine power loss"], "RETRIEVAL_DOCUMENT")[0]
    assert va == b.embed_raw(["engine power loss"], "RETRIEVAL_QUERY")[0]
    assert len(va) == 768
    assert norm(va) != pytest.approx(1.0, abs=1e-3)


def test_fake_different_texts_give_different_vectors() -> None:
    fake = FakeEmbedder()
    one, two = fake.embed_raw(["icing", "fuel exhaustion"], "RETRIEVAL_DOCUMENT")
    assert one != two


def test_embedder_normalizes_documents_and_queries() -> None:
    embedder = Embedder(FakeEmbedder())
    docs = embedder.embed_documents(["a", "b"])
    query = embedder.embed_query("what happened?")
    assert [norm(v) for v in [*docs, query]] == pytest.approx([1.0, 1.0, 1.0])


def test_embedder_uses_the_right_task_type() -> None:
    fake = FakeEmbedder()
    embedder = Embedder(fake)
    embedder.embed_documents(["chunk"])
    embedder.embed_query("question")
    assert fake.task_types == ["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"]


def test_one_batch_is_one_request_and_empty_input_is_free() -> None:
    fake = FakeEmbedder()
    embedder = Embedder(fake)
    assert embedder.embed_documents([]) == []
    embedder.embed_documents(["a", "b", "c"])
    assert (fake.requests, fake.texts_embedded) == (1, 3)


def test_model_id_includes_dimensions() -> None:
    assert Embedder(FakeEmbedder(dimensions=8)).model_id == "fake-embedding@8"


def test_wrong_dimension_count_is_an_error() -> None:
    class Broken(FakeEmbedder):
        def _vector(self, text: str) -> list[float]:
            return [1.0, 2.0]

    with pytest.raises(EmbeddingError, match="Expected 768 dimensions"):
        Embedder(Broken()).embed_query("x")


def test_simulated_failure_after_n_requests() -> None:
    fake = FakeEmbedder(fail_after_requests=1)
    fake.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    with pytest.raises(EmbeddingError):
        fake.embed_raw(["b"], "RETRIEVAL_DOCUMENT")
