"""The quote check, the page of a quote and the fuzzy ratio (D-017, D-029)."""

import pytest

from app.generation.citations import (
    MAX_QUOTE_CHARS,
    best_fuzzy_ratio,
    check_quote,
    page_at,
    prompt_view,
    quote_page,
    stored_offset,
)

CHUNK = (
    "The pilot of the twin-\nengine airplane reported a loss of\n"
    "power shortly after takeoff.\n\nThe engine was examined after the accident."
)


def test_exact_quote_passes() -> None:
    check = check_quote("reported a loss of power shortly after takeoff", CHUNK)
    assert check.ok and check.problem is None


def test_line_breaks_and_spaces_in_the_quote_do_not_matter() -> None:
    assert check_quote("reported   a loss of\npower shortly", CHUNK).ok


def test_line_end_hyphen_quote_passes_only_with_reflow() -> None:
    assert check_quote("the twin-engine airplane reported", CHUNK).ok


def test_a_quote_crossing_a_paragraph_break_passes() -> None:
    assert check_quote("after takeoff. The engine was examined", CHUNK).ok


def test_changed_words_fail() -> None:
    check = check_quote("reported a total loss of power shortly after takeoff", CHUNK)
    assert (check.ok, check.problem) == (False, "not_found")


def test_curly_versus_straight_apostrophe_fails() -> None:
    chunk = "The pilot’s decision to continue the flight was the cause."
    assert check_quote("The pilot’s decision to continue", chunk).ok
    assert check_quote("The pilot's decision to continue", chunk).problem == "not_found"


def test_case_matters() -> None:
    assert check_quote("the engine was examined after the accident", CHUNK).problem == "not_found"


def test_length_limits() -> None:
    assert check_quote("loss of power", CHUNK).problem == "too_short"  # 13 characters
    assert check_quote("x" * (MAX_QUOTE_CHARS + 1), CHUNK).problem == "not_found"
    assert check_quote("   ", CHUNK).problem == "too_short"


TWO_PAGES = "end of page four text\nstart of page five text"
SPANS = [{"page": 4, "start": 100, "end": 121}, {"page": 5, "start": 0, "end": 23}]


def test_page_of_a_quote() -> None:
    assert len(TWO_PAGES) == (121 - 100) + 1 + 23
    on_five = check_quote("start of page five text", TWO_PAGES)
    across = check_quote("page four text start of page", TWO_PAGES)
    assert quote_page(TWO_PAGES, SPANS, on_five) == 5
    assert quote_page(TWO_PAGES, SPANS, across) == 4  # the page where the quote STARTS


def test_stored_offset_skips_reflow_changes() -> None:
    view = prompt_view(CHUNK)
    position = view.index("engine airplane")
    assert CHUNK[stored_offset(CHUNK, position) :].startswith("engine airplane")
    with pytest.raises(ValueError):
        stored_offset(CHUNK, view.index(" "))  # a space is not a character of the stored text


def test_page_at_limits() -> None:
    assert page_at(SPANS, 0) == 4
    assert page_at(SPANS, 22) == 5
    with pytest.raises(ValueError, match="past the end"):
        page_at(SPANS, len(TWO_PAGES))
    with pytest.raises(ValueError):
        quote_page(TWO_PAGES, SPANS, check_quote("nowhere in this chunk at all", TWO_PAGES))


def test_fuzzy_ratio_is_for_the_log() -> None:
    assert best_fuzzy_ratio("reported a loss of power shortly", CHUNK) == 1.0
    close = best_fuzzy_ratio("reported a total loss of power", CHUNK)
    far = best_fuzzy_ratio("the weather was clear with unlimited visibility", CHUNK)
    assert 0.7 < close < 1.0
    assert far < 0.6
    assert best_fuzzy_ratio("", CHUNK) == 0.0


# Five sentences of 89 characters: 445 in all, like the smoke-test quote (Q8, WPR19FA096).
SENTENCES = [
    f"Sentence {i} says the left engine of the twin airplane lost power over the ridge line."
    for i in range(1, 6)
]
LONG_CHUNK = "Intro text.\n" + "\n".join(SENTENCES) + "\nMore text."
LONG_QUOTE = " ".join(SENTENCES)


def test_an_exact_quote_that_is_too_long_is_cut_at_a_sentence_end() -> None:
    assert len(LONG_QUOTE) > MAX_QUOTE_CHARS
    check = check_quote(LONG_QUOTE, LONG_CHUNK)
    assert check.ok and check.problem is None and check.truncated
    assert check.quote == " ".join(SENTENCES[:4])  # the last whole sentence within 400
    assert len(check.quote) <= MAX_QUOTE_CHARS
    assert LONG_QUOTE.startswith(check.quote)  # a verbatim prefix
    assert prompt_view(LONG_CHUNK).find(check.quote) == check.view_start


def test_an_exact_long_quote_without_a_sentence_end_is_cut_at_400() -> None:
    words = " ".join(f"word{i}" for i in range(120))  # no ".", "?" or "!" at all
    check = check_quote(words, f"Before. {words} after")
    assert check.ok and check.truncated
    assert check.quote == words[:MAX_QUOTE_CHARS]


def test_a_long_quote_that_is_not_exact_still_fails() -> None:
    changed = LONG_QUOTE.replace("Sentence 5", "Sentence 6")
    check = check_quote(changed, LONG_CHUNK)
    assert (check.ok, check.problem, check.truncated) == (False, "not_found", False)


def test_quotes_within_the_limit_are_not_marked_truncated() -> None:
    assert not check_quote(SENTENCES[0], LONG_CHUNK).truncated


def test_a_sentence_end_before_a_closing_quote_mark_counts() -> None:
    # Q8 of the smoke test: '... at his “four o’clock ... three miles.” The pilot ...'
    first = "About 1144, the pilot reported that he had “lost” the right engine."
    second = "The controller said the airport was at his “seven o’clock and five miles.”"
    third = "The pilot stated that he " + "then turned and climbed and " * 12 + "landed."
    quote = f"{first} {second} {third}"
    assert len(quote) > MAX_QUOTE_CHARS and len(f"{first} {second} The") < MAX_QUOTE_CHARS
    check = check_quote(quote, f"Intro. {quote} End.")
    assert check.ok and check.truncated
    assert check.quote == f"{first} {second}"
