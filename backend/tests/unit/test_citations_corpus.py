"""The page map of the citation check on the real corpus (D-029). Marker `corpus`:
local PDFs and the manifest only, no network; FAILS (never skips) when missing."""

import pytest

from app.corpus.manifest import MANIFEST_PATH, RAW_ROOT, read_manifest
from app.generation.citations import page_at, prompt_view, stored_offset
from app.ingestion.chunker import PRESETS, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.pipeline import parse_bytes

STEP = 37  # check every 37th character of the view: all chunks, bounded time


@pytest.mark.corpus
def test_view_positions_map_to_the_right_stored_character_and_page() -> None:
    entries = read_manifest(MANIFEST_PATH)
    chunks = checked = 0
    for e in entries:
        path = RAW_ROOT / e.path
        assert path.is_file(), f"{path} is missing"
        pages = clean_pages(parse_bytes(path, path.read_bytes())).pages
        text_of = {p.number: p.text for p in pages}
        for preset, cfg in PRESETS.items():
            for c in chunk_pages(pages, cfg):
                spans = [{"page": s.page, "start": s.start, "end": s.end} for s in c.spans]
                joined = "\n".join(text_of[s.page][s.start : s.end] for s in c.spans)
                assert c.text == joined, f"{e.accident_number} {preset} {c.index}"
                # Independent page of every stored character ("\n" joiners get None).
                owner: list[int | None] = []
                for i, s in enumerate(c.spans):
                    if i:
                        owner.append(None)
                    owner += [s.page] * (s.end - s.start)
                view = prompt_view(c.text)
                assert "".join(view.split()) == "".join(c.text.split())
                for position in range(0, len(view), STEP):
                    if view[position].isspace():
                        continue
                    offset = stored_offset(c.text, position)
                    assert c.text[offset] == view[position]
                    assert page_at(spans, offset) == owner[offset]
                    checked += 1
                chunks += 1
    print(f"\n{chunks} chunks, {checked} positions checked")
    assert chunks >= 1150
