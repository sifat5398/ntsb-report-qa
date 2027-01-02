"""Copy the 24 reports from the local database to the live one (D-036, step 5).

    dump     local database -> data/deploy/ (chunks with their vectors)
    load     migrations, rows, the read-only user for the app, then `check`
    check    is the live database the same as the dump, and can the app's user only read?

No model call: the vectors are copied, and the ids stay the same. Use the make targets.

The address of the live database is in backend/deploy.env (git-ignored):

    DEPLOY_DATABASE_URL=...        as copied from Supabase, with "[YOUR-PASSWORD]" still in it
    DEPLOY_DATABASE_PASSWORD=...

`load` adds READER_DATABASE_URL, the address for the app. Nothing here prints an address or
a password.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
from dotenv import dotenv_values
from psycopg import errors, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.api.documents import REPORTS
from app.api.ready import complete_reports
from app.config import get_settings
from app.corpus.manifest import REPO_ROOT
from app.db.migrate import MigrationError, apply_migrations
from app.ingestion.store import Conn
from app.retrieval.vector import vector_search

ENV_FILE = REPO_ROOT / "backend" / "deploy.env"
DUMP_DIR = REPO_ROOT / "data" / "deploy"
TABLES = ("documents", "chunks")  # in this order: chunks point to documents
READER = "ntsb_reader"
PLACEHOLDER = "[YOUR-PASSWORD]"
TRANSACTION_POOLER_PORT = "6543"


class DeployError(Exception):
    """A message for the person at the terminal. Never with an address or a password."""


# ---------------------------------------------------------------- where to


def target_conninfo(url: str | None, password: str | None) -> str:
    """Checked before any connection: the live database, never the local one by mistake."""
    if not url:
        raise DeployError(f"DEPLOY_DATABASE_URL is missing in {ENV_FILE.name}")
    try:
        parts = conninfo_to_dict(url.replace(PLACEHOLDER, ""))
    except psycopg.ProgrammingError:
        raise DeployError("DEPLOY_DATABASE_URL is not a database address") from None
    # A password inside the address breaks it when it has an @ or a /, and a piece of it would
    # then be taken for the host, and shown in an error.
    if parts.get("password") or not password:
        raise DeployError(
            f"Keep {PLACEHOLDER} in the address, and put the password in DEPLOY_DATABASE_PASSWORD"
        )
    parts["password"] = password
    if str(parts.get("port")) == TRANSACTION_POOLER_PORT:
        raise DeployError("Port 6543 is the transaction pooler. Copy the SESSION pooler (5432).")
    host = str(parts.get("host") or "localhost")
    if host in ("localhost", "127.0.0.1", "::1"):
        if not str(parts.get("dbname", "")).endswith("_test"):
            raise DeployError("This is a database on your own computer, not the live one.")
    else:
        parts["sslmode"] = "require"
    return make_conninfo(**{name: str(v) for name, v in parts.items() if v is not None})


def read_target(env_file: Path) -> tuple[str, str | None]:
    """The admin's conninfo, and the address for the app if it exists already."""
    values = dotenv_values(env_file)
    admin = target_conninfo(
        values.get("DEPLOY_DATABASE_URL"), values.get("DEPLOY_DATABASE_PASSWORD")
    )
    return admin, values.get("READER_DATABASE_URL")


def reader_url(admin: str, password: str) -> str:
    """The same database as another user. Supabase's pooler wants "user.project"."""
    parts = conninfo_to_dict(admin)
    _, dot, project = str(parts["user"]).partition(".")
    user = quote(f"{READER}{dot}{project}")
    mode = f"?sslmode={parts['sslmode']}" if "sslmode" in parts else ""
    place = f"{parts.get('host', 'localhost')}:{parts.get('port', 5432)}/{parts['dbname']}"
    return f"postgresql://{user}:{quote(password)}@{place}{mode}"


# ---------------------------------------------------------------- copy


def _columns(conn: Conn, table: str) -> list[str]:
    """Without generated columns: Postgres makes those again."""
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public'"
        " AND table_name = %s AND is_generated = 'NEVER' ORDER BY ordinal_position",
        (table,),
    ).fetchall()
    return [r[0] for r in rows]


def _list(columns: list[str]) -> sql.Composed:
    return sql.SQL(", ").join(map(sql.Identifier, columns))


def export(conn: Conn, table: str, columns: list[str]) -> bytes:
    """All rows as text in a fixed order, so equal tables give equal bytes."""
    query = sql.SQL("COPY (SELECT {} FROM {} ORDER BY id) TO STDOUT").format(
        _list(columns), sql.Identifier(table)
    )
    with conn.cursor() as cur, cur.copy(query) as copy:
        return b"".join(bytes(part) for part in copy)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dump(source: str, folder: Path) -> dict[str, Any]:
    with psycopg.connect(source) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL TimeZone = 'UTC'")
        total = conn.execute("SELECT count(*) FROM documents").fetchone()
        if total != (len(REPORTS),) or complete_reports(source) != len(REPORTS):
            raise DeployError(
                f"The local database must hold exactly the {len(REPORTS)} complete reports."
            )
        columns = {t: _columns(conn, t) for t in TABLES}
        data = {t: export(conn, t, columns[t]) for t in TABLES}
    folder.mkdir(parents=True, exist_ok=True)
    for table, rows in data.items():
        (folder / f"{table}.copy").write_bytes(rows)
    meta = {
        "made": datetime.now(UTC).isoformat(timespec="seconds"),
        "columns": columns,
        "rows": {t: data[t].count(b"\n") for t in TABLES},  # COPY writes a line break as \n
        "sha256": {t: sha256(data[t]) for t in TABLES},
    }
    (folder / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def read_dump(folder: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        data = {t: (folder / f"{t}.copy").read_bytes() for t in TABLES}
    except FileNotFoundError:
        raise DeployError("There is no dump yet. Run: make deploy-dump") from None
    if {t: sha256(rows) for t, rows in data.items()} != meta["sha256"]:
        raise DeployError("The dump was changed or is not complete. Run: make deploy-dump")
    return meta, data


def insert(conn: Conn, meta: dict[str, Any], data: dict[str, bytes]) -> None:
    for table in TABLES:
        query = sql.SQL("COPY {} ({}) FROM STDIN").format(
            sql.Identifier(table), _list(meta["columns"][table])
        )
        with conn.cursor() as cur, cur.copy(query) as copy:
            copy.write(data[table])


def different_table(conn: Conn, meta: dict[str, Any]) -> str | None:
    """The first table that is not the same as in the dump."""
    conn.execute("SET TimeZone = 'UTC'")
    for table in TABLES:
        if sha256(export(conn, table, meta["columns"][table])) != meta["sha256"][table]:
            return table
    return None


def load(admin: str, folder: Path, *, replace: bool) -> None:
    """All or nothing: after an error the live database has the same rows as before."""
    meta, data = read_dump(folder)
    apply_migrations(admin)
    with psycopg.connect(admin) as conn:
        conn.execute("LOCK TABLE documents, chunks IN ACCESS EXCLUSIVE MODE")
        if conn.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
            if not replace:
                raise DeployError(
                    "The live database already has reports. To empty it first, run:"
                    " make deploy-load ARGS=--replace"
                )
            conn.execute("TRUNCATE chunks, documents")
        insert(conn, meta, data)
        _close_the_web_api(conn)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute("ANALYZE documents, chunks")


def _close_the_web_api(conn: Conn) -> None:
    """Supabase can publish tables over the web to these roles. We never use that."""
    names = ["anon", "authenticated"]
    for (role,) in conn.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (names,)):
        conn.execute(
            sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(
                sql.Identifier(role)
            )
        )


# ---------------------------------------------------------------- the user of the app


def set_reader(admin: str) -> str:
    """Creates the read-only user, or gives it a new password. Returns its address."""
    password = secrets.token_urlsafe(32)
    with psycopg.connect(admin) as conn:
        # Only a hash goes to the server: it may write this statement into its own log.
        hashed = conn.pgconn.encrypt_password(
            password.encode(), READER.encode(), b"scram-sha-256"
        ).decode()
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,)).fetchone()
        role = sql.Identifier(READER)
        conn.execute(
            sql.SQL("{} ROLE {} LOGIN PASSWORD {}").format(
                sql.SQL("ALTER" if exists else "CREATE"), role, sql.Literal(hashed)
            )
        )
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        conn.execute(sql.SQL("GRANT SELECT ON documents, chunks TO {}").format(role))
    return reader_url(admin, password)


def save_reader(env_file: Path, url: str) -> None:
    text = env_file.read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if not line.startswith("READER_DATABASE_URL=")]
    env_file.write_text("\n".join([*kept, f"READER_DATABASE_URL={url}", ""]), encoding="utf-8")
    os.chmod(env_file, 0o600)


# ---------------------------------------------------------------- check


def check(admin: str, reader: str, folder: Path) -> list[str]:
    """What was checked. Raises at the first difference."""
    meta, _ = read_dump(folder)
    with psycopg.connect(admin) as conn:
        if table := different_table(conn, meta):
            raise DeployError(f"The table {table} is not the same as in the dump.")
    found = complete_reports(reader)
    if found != len(REPORTS):
        raise DeployError(f"Only {found} of {len(REPORTS)} reports are complete.")
    with psycopg.connect(reader, autocommit=True) as conn:
        check_search(conn)
        _check_read_only(conn)
    return [
        f"{meta['rows']['documents']} reports and {meta['rows']['chunks']} chunks,"
        " the same as in the dump",
        "the app's user can search",
        "the app's user can change nothing",
    ]


def check_search(conn: Conn) -> None:
    """A stored vector must find its own chunk: no model is needed for this."""
    row = conn.execute(
        "SELECT embedding::text, embedding_model, count(*) OVER () FROM chunks"
        " WHERE chunk_config = 'small' ORDER BY id LIMIT 1"
    ).fetchone()
    assert row is not None
    hits = vector_search(conn, json.loads(row[0]), config="small", model_id=row[1], limit=50)
    if len(hits) != min(50, row[2]):
        raise DeployError("The vector search finds too few chunks.")
    if abs(hits[0].similarity - 1) > 1e-4:
        raise DeployError("The vector search does not find a chunk by its own vector.")


def _check_read_only(conn: Conn) -> None:
    attempts: tuple[sql.SQL, ...] = (
        sql.SQL("DELETE FROM chunks WHERE false"),
        sql.SQL("UPDATE documents SET title = title WHERE false"),
        sql.SQL("INSERT INTO documents SELECT * FROM documents WHERE false"),
        sql.SQL("CREATE TABLE public.not_allowed (x int)"),
        sql.SQL("SELECT 1 FROM schema_migrations"),
    )
    for statement in attempts:
        try:
            with conn.transaction(force_rollback=True):
                conn.execute(statement)
        except errors.InsufficientPrivilege:
            continue
        raise DeployError("The app's user can do more than read.")


# ---------------------------------------------------------------- the command


def run(argv: list[str], env_file: Path, folder: Path, confirm: Callable[[str], str]) -> None:
    parser = argparse.ArgumentParser(prog="deploy")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("dump")
    commands.add_parser("load").add_argument("--replace", action="store_true")
    commands.add_parser("check")
    args = parser.parse_args(argv)

    if args.command == "dump":
        meta = dump(get_settings().database_url, folder)
        print(f"Saved {meta['rows']['documents']} reports and {meta['rows']['chunks']} chunks.")
        return
    admin, reader = read_target(env_file)
    if args.command == "load":
        meta, _ = read_dump(folder)
        what = "EMPTY the live database, then load" if args.replace else "Load"
        rows = f"{meta['rows']['documents']} reports and {meta['rows']['chunks']} chunks"
        if confirm(f"{what} {rows} (dump of {meta['made']}). Type yes: ").strip() != "yes":
            raise DeployError("Stopped. Nothing was changed.")
        load(admin, folder, replace=args.replace)
        if reader is None:  # a second load keeps the password that Render already has
            reader = set_reader(admin)
            save_reader(env_file, reader)
            print(f"The address for the app is now in {env_file.name}: READER_DATABASE_URL")
    if reader is None:
        raise DeployError("READER_DATABASE_URL is missing. Run: make deploy-load")
    for line in check(admin, reader, folder):
        print(f"OK: {line}")


def main() -> int:
    try:
        run(sys.argv[1:], ENV_FILE, DUMP_DIR, input)
    except (DeployError, MigrationError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
    except psycopg.Error as exc:
        # The server's text can name the host and the user, but not the password.
        print(f"Database error ({type(exc).__name__}): {exc}", file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
