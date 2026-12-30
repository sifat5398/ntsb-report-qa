"""The fixed list of report links (D-035)."""

from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.api.documents import REPORTS, load_reports
from app.corpus.manifest import write_manifest


def test_24_reports_all_on_data_ntsb_gov() -> None:
    assert len(REPORTS) == 24
    for entry in REPORTS.values():
        url = urlsplit(entry.source_url)
        assert (url.scheme, url.netloc) == ("https", "data.ntsb.gov")


@pytest.mark.parametrize(
    "link",
    [
        "http://data.ntsb.gov/x/pdf",
        "https://data.ntsb.gov.evil.example/x/pdf",
        "https://data.ntsb.gov@evil.example/x/pdf",
        "https://evil.example/data.ntsb.gov/pdf",
        "javascript:alert(1)//data.ntsb.gov/",
        "",
    ],
)
def test_any_other_link_is_refused(tmp_path: Path, link: str) -> None:
    path = tmp_path / "manifest.csv"
    write_manifest(path, [replace(next(iter(REPORTS.values())), source_url=link)])
    with pytest.raises(ValueError, match="not a data.ntsb.gov link"):
        load_reports(path)


def test_missing_list_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no reports"):
        load_reports(tmp_path / "manifest.csv")
