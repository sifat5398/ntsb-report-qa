"""Choose the corpus from the CAROL exports with the fixed seed (D-026). NO network.

    cd backend && uv run python ../scripts/select_reports.py

Reads data/raw/carol/*.csv (checked against the committed sha256 values), the
samples in data/raw/samples/ and any PDFs already in data/raw/corpus/. Prints
the pool per era and the plan, and writes data/corpus/manifest.csv,
rejected.csv and selection.json.
"""

import sys

from app.corpus.workflow import select_main

if __name__ == "__main__":
    sys.exit(select_main())
