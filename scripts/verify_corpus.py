"""Check every corpus PDF against data/corpus/manifest.csv (D-026). NO network.

    cd backend && uv run python ../scripts/verify_corpus.py

Exit 1 when a file is missing, its sha256 or page count differs, or a PDF is
in neither the manifest nor rejected.csv.
"""

import sys

from app.corpus.workflow import verify_main

if __name__ == "__main__":
    sys.exit(verify_main())
