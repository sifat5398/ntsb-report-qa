"""Download the selected NTSB report PDFs politely, then re-select (D-026).

SENDS REAL HTTP REQUESTS to data.ntsb.gov (no Gemini calls, no quota):
robots.txt first, then one request every 5-6 s, at most --max-files (20)
new PDFs per run. Exit 2 = not finished: run the same command again.

    cd backend && uv run python ../scripts/download_reports.py --max-files 20

PDFs go to data/raw/corpus/ (git-ignored, never committed).
"""

import sys

from app.corpus.workflow import download_main

if __name__ == "__main__":
    sys.exit(download_main())
