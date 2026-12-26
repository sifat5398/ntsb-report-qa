"""Ingestion pipeline: files -> parse -> clean -> chunk (both presets) -> store -> embed.

The CLI (app.ingestion.cli) wires in the real embedder and asks before spending
quota; this module holds the logic so tests can run it with a fake embedder.
See DECISIONS.md D-023.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from app.embedding.base import Embedder
from app.embedding.cache import EmbeddingCache, text_hash
from app.embedding.gemini import plan_batches
from app.embedding.ratelimit import (
    DEFAULT_MAX_TEXTS_PER_MIN,
    DEFAULT_MAX_TOKENS_PER_MIN,
    estimate_tokens,
)
from app.ingestion.chunker import PRESETS, Chunk, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.models import Page
from app.ingestion.parser import SUPPORTED_SUFFIXES, ParseError, parse_pdf, parse_text
from app.ingestion.store import (
    DEFAULT_BATCH_SIZE,
    Conn,
    DocumentMeta,
    EmbedInputMode,
    NewDocument,
    build_context,
    embed_input,
    embed_pending,
    pending_chunks,
    save_document,
    update_metadata,
)

# NTSB accident numbers, e.g. ANC21LA073, CEN23FA333 (an optional trailing letter
# appears on some multi-aircraft dockets).
ACCIDENT_NUMBER = re.compile(r"^[A-Z]{3}\d{2}[A-Z]{2}\d{3}[A-Z]?$")
# D-020: measured 4.2 (full reports) to 4.4 (probe) on the AI Studio dashboard. The lower
# end gives the higher token estimate, so the printed estimate does not undercount.
MEASURED_CHARS_PER_TOKEN = 4.2

Log = Callable[[str], None]
# (path, bytes, metadata) -> prepared file, or ParseError: prepare_file or the file guard.
Prepare = Callable[[Path, bytes, "DocumentMeta | None"], "PreparedFile"]


@dataclass(frozen=True, slots=True)
class PreparedFile:
    path: Path
    doc: NewDocument
    chunks: dict[str, list[Chunk]]


@dataclass
class IngestSummary:
    new: int = 0
    existing: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)  # (file name, error)
    chunks_saved: int = 0
    metadata_updated: int = 0  # already ingested; only title and source_url changed


@dataclass(frozen=True, slots=True)
class Estimate:
    texts: int  # chunk inputs that need embedding
    unique: int  # identical inputs are sent once
    cached: int  # unique inputs already in the disk cache (cost 0)
    send: int  # TEXTS that will really be sent: what Google's daily and per-minute limits count
    chars: int  # characters that will really be sent
    requests: int  # HTTP calls (counted separately by Google; not what the limits count)
    tokens_limiter: int  # our deliberately high estimate (chars / 3)
    tokens_measured: int  # chars / 4.2, the ratio measured on the dashboard
    minutes_at_limit: float  # lower bound on time, from the limiter's texts and tokens per minute


def find_files(paths: Iterable[Path]) -> list[Path]:
    """Folders give their supported files (sorted, recursive); files are kept as given."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found += sorted(
                p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES
            )
        else:
            found.append(path)
    return list(dict.fromkeys(found))


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def accident_number_from_name(path: Path) -> str | None:
    stem = path.stem.upper()
    return stem if ACCIDENT_NUMBER.match(stem) else None


def parse_bytes(path: Path, data: bytes) -> list[Page]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(data)
    if suffix in {".md", ".txt"}:
        return parse_text(data)
    raise ParseError(f"Unsupported file type {suffix!r}. Use .pdf, .md or .txt.")


def check_meta(path: Path, meta: DocumentMeta) -> None:
    """The embedded context uses the accident number from the file name: never let it change."""
    own = accident_number_from_name(path)
    if meta.accident_number != own:
        raise ValueError(
            f"metadata is for {meta.accident_number}, but {path.name} is {own or 'not a report'}"
        )


def prepare_file(path: Path, data: bytes, meta: DocumentMeta | None = None) -> PreparedFile:
    """Parse, clean and chunk. `meta` sets title and source_url, and never the text or context."""
    return chunk_cleaned(path, data, clean_pages(parse_bytes(path, data)).pages, meta)


def chunk_cleaned(
    path: Path, data: bytes, pages: Sequence[Page], meta: DocumentMeta | None = None
) -> PreparedFile:
    """The second half of prepare_file, for pages that are already parsed and cleaned.
    The file guard (app.guardrails.parse_worker) uses it too, so both make the same chunks."""
    if meta is not None:
        check_meta(path, meta)
    markdown = path.suffix.lower() == ".md"
    chunks = {name: chunk_pages(pages, cfg, markdown=markdown) for name, cfg in PRESETS.items()}
    if not all(chunks.values()):
        raise ParseError("No text left after cleaning; nothing to index.")
    doc = NewDocument(
        title=meta.title if meta else path.stem,
        content_hash=file_hash(data),
        page_count=len(pages),
        accident_number=accident_number_from_name(path),
        source_url=(meta.source_url or None) if meta else None,
    )
    return PreparedFile(path, doc, chunks)


def embed_inputs(prepared: PreparedFile, mode: EmbedInputMode) -> list[str]:
    return [
        embed_input(build_context(prepared.doc, c.section), c.text, mode)
        for chunks in prepared.chunks.values()
        for c in chunks
    ]


def estimate(
    texts: Sequence[str],
    cache: EmbeddingCache | None = None,
    *,
    model: str = "gemini-embedding-001",
    dimensions: int = 768,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> Estimate:
    """What embedding `texts` (in embedding order) will cost.

    Follows the real path exactly: embed_pending cuts the texts into store
    batches of `batch_size`; for each, the cache sends only texts it has not
    seen; GeminiEmbedder splits those into requests (plan_batches). Cached texts
    and duplicates cost nothing.
    """
    unique = list(dict.fromkeys(texts))
    cached: set[str] = set()
    if cache is not None:
        hashes = [text_hash(t) for t in unique]
        hits = cache.get_many(model, dimensions, "RETRIEVAL_DOCUMENT", hashes)
        cached = {t for t in unique if text_hash(t) in hits}
    seen = set(cached)
    requests = 0
    to_send: list[str] = []
    for start in range(0, len(texts), batch_size):
        new = [t for t in dict.fromkeys(texts[start : start + batch_size]) if t not in seen]
        seen.update(new)
        to_send += new
        requests += len(plan_batches(new))
    chars = sum(len(t) for t in to_send)
    tokens_limiter = sum(estimate_tokens(t) for t in to_send)
    return Estimate(
        texts=len(texts),
        unique=len(unique),
        cached=len(cached),
        send=len(to_send),
        chars=chars,
        requests=requests,
        tokens_limiter=tokens_limiter,
        tokens_measured=round(chars / MEASURED_CHARS_PER_TOKEN),
        minutes_at_limit=max(
            tokens_limiter / DEFAULT_MAX_TOKENS_PER_MIN, len(to_send) / DEFAULT_MAX_TEXTS_PER_MIN
        ),
    )


def save_files(
    conn: Conn,
    files: Sequence[Path],
    log: Log = print,
    metadata: Mapping[str, DocumentMeta] | None = None,
    prepare: Prepare = prepare_file,
) -> IngestSummary:
    """Parse, chunk and save every file. A bad file is reported and skipped.

    `metadata` maps an accident number (from the file name) to its title and
    source_url. For a file that is already ingested, only those two fields are
    updated: no re-chunking and no re-embedding (D-026).
    """
    summary = IngestSummary()
    for i, path in enumerate(files, 1):
        prefix = f"[{i}/{len(files)}] {path.name}:"
        try:
            data = path.read_bytes()
        except OSError as exc:
            summary.failed.append((path.name, f"cannot read file ({exc.strerror})"))
            log(f"{prefix} FAILED, cannot read file ({exc.strerror})")
            continue
        number = accident_number_from_name(path)
        meta = metadata.get(number) if metadata and number else None
        row = conn.execute(
            "SELECT status FROM documents WHERE content_hash = %s", (file_hash(data),)
        ).fetchone()
        if row is not None:
            summary.existing += 1
            if meta is not None and update_metadata(conn, file_hash(data), meta):
                summary.metadata_updated += 1
                log(f"{prefix} already ingested (status: {row[0]}), title and source_url updated")
            else:
                log(f"{prefix} already ingested (status: {row[0]}), skipped")
            continue
        try:
            prepared = prepare(path, data, meta)
        except ParseError as exc:
            summary.failed.append((path.name, str(exc)))
            log(f"{prefix} FAILED, {exc}")
            continue
        _, created = save_document(conn, prepared.doc, prepared.chunks)
        counts = {name: len(chunks) for name, chunks in prepared.chunks.items()}
        summary.new += int(created)
        summary.chunks_saved += sum(counts.values()) if created else 0
        per_preset = ", ".join(f"{name} {n}" for name, n in counts.items())
        log(f"{prefix} new, {prepared.doc.page_count} pages, chunks: {per_preset}")
    return summary


def pending_inputs(conn: Conn, model_id: str, mode: EmbedInputMode) -> list[str]:
    return [p.input for p in pending_chunks(conn, model_id, mode)]


def embed_all(
    conn: Conn,
    embedder: Embedder,
    mode: EmbedInputMode,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    log: Log = print,
    requests_sent: Callable[[], int] | None = None,
) -> int:
    """Embed every pending chunk (all documents). Returns how many were embedded."""

    def progress(done: int, total: int) -> None:
        sent = f", HTTP calls so far: {requests_sent()}" if requests_sent else ""
        log(f"  embedded {done}/{total} chunks{sent}")

    return embed_pending(conn, embedder, mode, batch_size=batch_size, on_batch=progress).embedded
