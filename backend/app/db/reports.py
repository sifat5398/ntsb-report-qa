"""The 24 reports for a fresh clone: text and vectors, without PDFs, key or quota (D-037).

    load [FILE]   download the archive (or take FILE), check it, fill an EMPTY local database
    pack          owner only: data/deploy/ (make deploy-dump) -> one archive for a GitHub Release
    check         owner only: is that archive there, and is it the one that the repo names?

The repo names the archive and its sha256 in data/corpus/dataset.json. Any other file is
refused before it is unpacked. Use the make targets. No model call.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tarfile
from pathlib import Path
from typing import Any

import httpx
import psycopg

from app.api.ready import complete_reports
from app.config import get_settings
from app.corpus.manifest import CORPUS_DIR, REPO_ROOT
from app.db.deploy import (
    DUMP_DIR,
    TABLES,
    DeployError,
    check_search,
    different_table,
    insert,
    read_dump,
    sha256,
)
from app.db.migrate import MigrationError, apply_migrations

DATASET = CORPUS_DIR / "dataset.json"
DOWNLOADS = REPO_ROOT / "data" / "cache"  # git-ignored
NAME = "ntsb-reports-v1.tar.xz"
URL = f"https://github.com/sifat5398/ntsb-report-qa/releases/download/reports-v1/{NAME}"
FILES = {"meta.json": "meta.json"} | {f"{t}.copy": t for t in TABLES}

NOTICE = """\
Text of 24 aviation accident reports of the US National Transportation Safety Board (NTSB),
for the app in https://github.com/sifat5398/ntsb-report-qa

Courtesy: National Transportation Safety Board

- The NTSB says that text prepared by its staff is not subject to copyright and is in the
  public domain: https://www.ntsb.gov/about/Policies
- This is not the complete reports. The text was extracted from the PDFs by a program, page
  headers were removed, and it was cut into overlapping pieces. There are no photos and no
  illustrations. The link to each original report is in documents.copy.
- The text names investigators and other participants, as published by the NTSB.
- The vectors were made with Google's gemini-embedding-001.
- This is not a product of the NTSB, and the NTSB does not endorse it. Do not use it for
  safety decisions; read the original report.

Files: meta.json (columns, number of rows, sha256), documents.copy and chunks.copy
(PostgreSQL COPY text format).
"""


# ---------------------------------------------------------------- pack


def archive(files: dict[str, bytes]) -> bytes:
    """The same content gives the same bytes: no dates and no user names inside."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:xz", preset=9) as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


def pack(folder: Path, dataset: Path) -> Path:
    meta, _ = read_dump(folder)
    files = {name: (folder / name).read_bytes() for name in FILES}
    content = archive({"NOTICE.txt": NOTICE.encode()} | files)
    target = folder / NAME
    target.write_bytes(content)
    facts = {"url": URL, "sha256": sha256(content), "bytes": len(content), "rows": meta["rows"]}
    dataset.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    return target


def packed(folder: Path, facts: dict[str, Any]) -> Path:
    """Before an upload: the archive, if it is there and right."""
    path = folder / NAME
    if not path.is_file():
        raise DeployError(f"{path} is missing. Run: make reports-pack")
    checked(path.read_bytes(), facts)
    return path


# ---------------------------------------------------------------- get


def download(facts: dict[str, Any], client: httpx.Client) -> bytes:
    content = bytearray()
    try:
        with client.stream("GET", facts["url"]) as response:
            if response.status_code != 200:
                raise DeployError(f"Download failed: HTTP {response.status_code} {facts['url']}")
            for part in response.iter_bytes():
                content += part
                if len(content) > facts["bytes"]:
                    break  # not our file: the check refuses it
    except httpx.HTTPError as exc:
        raise DeployError(f"Download failed ({type(exc).__name__}): {facts['url']}") from None
    return bytes(content)


def checked(content: bytes, facts: dict[str, Any]) -> bytes:
    if sha256(content) != facts["sha256"]:
        raise DeployError("This is not the file that the repo names: the sha256 is different.")
    return content


def get(facts: dict[str, Any], folder: Path, client: httpx.Client) -> bytes:
    """From the folder if it is there and right, otherwise downloaded into it."""
    path = folder / NAME
    if path.is_file() and sha256(path.read_bytes()) == facts["sha256"]:
        return path.read_bytes()
    print(f"Downloading {facts['bytes'] / 1e6:.1f} MB from {facts['url']}")
    content = checked(download(facts, client), facts)
    folder.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return content


def unpack(content: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Only the files we know, in memory: nothing in the archive can choose a path."""
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:xz") as tar:
        found = {}
        for name, key in FILES.items():
            member = tar.extractfile(name)
            assert member is not None
            found[key] = member.read()
    return json.loads(found.pop("meta.json")), found


# ---------------------------------------------------------------- load


def load(database_url: str, content: bytes) -> str:
    """All or nothing. A database that has reports is never changed."""
    meta, data = unpack(content)
    apply_migrations(database_url)
    with psycopg.connect(database_url) as conn:
        conn.execute("LOCK TABLE documents, chunks IN ACCESS EXCLUSIVE MODE")
        if conn.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
            if different_table(conn, meta):
                raise DeployError(
                    "The database already has other reports. Nothing was changed."
                    " Use an empty database (DATABASE_URL in backend/.env)."
                )
            result = "were already there"
        else:
            insert(conn, meta, data)
            if table := different_table(conn, meta):
                raise DeployError(f"The table {table} is not the same as in the file.")
            result = "are loaded"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("ANALYZE documents, chunks")
        check_search(conn)
    return (
        f"{complete_reports(database_url)} reports ({meta['rows']['chunks']} chunks with their"
        f" vectors) {result}, the same as in the file. The search works."
    )


# ---------------------------------------------------------------- the command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reports")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pack")
    commands.add_parser("check")
    commands.add_parser("load").add_argument("file", nargs="?", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "pack":
            target = pack(DUMP_DIR, DATASET)
            facts = json.loads(DATASET.read_text(encoding="utf-8"))
            print(f"{target}\n{facts['bytes']} bytes, sha256 {facts['sha256']}")
            return 0
        facts = json.loads(DATASET.read_text(encoding="utf-8"))
        if args.command == "check":
            print(f"OK: upload this file: {packed(DUMP_DIR, facts)}")
            return 0
        if args.file is not None:
            if not args.file.is_file():
                raise DeployError(f"There is no file {args.file}")
            content = checked(args.file.read_bytes(), facts)
        else:
            with httpx.Client(follow_redirects=True, timeout=60) as client:
                content = get(facts, DOWNLOADS, client)
        print(f"OK: {load(get_settings().database_url, content)}")
    except (DeployError, MigrationError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
    except psycopg.OperationalError:
        print("Stopped: no connection to the database. Run: make db-up", file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
