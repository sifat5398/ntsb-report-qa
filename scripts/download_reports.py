"""Download the selected NTSB report PDFs politely, then re-select (D-026).

SENDS REAL HTTP REQUESTS to data.ntsb.gov (no Gemini calls, no quota):
robots.txt first (once per run), then one request every 15-20 s (D-028), at
most --max-files (20) new PDFs and at most --max-requests HTTP requests per run
(robots.txt, retries and failures all count). Exit 2 = not finished: run the
same command again later.

    cd backend && uv run python ../scripts/download_reports.py --max-files 20 --max-requests 12

PDFs go to data/raw/corpus/ (git-ignored, never committed).
"""

import sys

from app.corpus.workflow import download_main

if __name__ == "__main__":
    sys.exit(download_main())
