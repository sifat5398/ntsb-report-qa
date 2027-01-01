"""Where the 24 reports may be loaded, checked before any connection (D-036, step 5)."""

from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict

from app.db.deploy import DeployError, read_target, reader_url, run, save_reader, target_conninfo

POOLER = "aws-0-eu-central-1.pooler.supabase.com"
COPIED = f"postgresql://postgres.abcd:[YOUR-PASSWORD]@{POOLER}:5432/postgres"
PASSWORD = "p@ss/w:rd#1"  # signs that would break an address


def test_the_copied_address_and_the_password_are_put_together() -> None:
    parts = conninfo_to_dict(target_conninfo(COPIED, PASSWORD))
    assert (parts["host"], parts["user"], parts["password"]) == (POOLER, "postgres.abcd", PASSWORD)
    assert parts["sslmode"] == "require"


@pytest.mark.parametrize(
    ("url", "password", "message"),
    [
        (None, None, "DEPLOY_DATABASE_URL is missing"),
        (COPIED, None, "put the password in DEPLOY_DATABASE_PASSWORD"),
        (COPIED.replace("[YOUR-PASSWORD]", PASSWORD), None, "put the password in"),
        (COPIED.replace("[YOUR-PASSWORD]", PASSWORD), PASSWORD, "put the password in"),
        (COPIED.replace("5432", "6543"), PASSWORD, "Port 6543"),
        ("postgresql://[bad", PASSWORD, "not a database address"),
        ("postgresql://postgres@localhost:5432/ntsb_rag", PASSWORD, "your own computer"),
        ("postgresql://postgres@127.0.0.1/ntsb_rag", PASSWORD, "your own computer"),
        ("dbname=ntsb_rag", PASSWORD, "your own computer"),
    ],
)
def test_a_wrong_address_stops_without_showing_it(
    url: str | None, password: str | None, message: str
) -> None:
    with pytest.raises(DeployError, match=message) as error:
        target_conninfo(url, password)
    assert PASSWORD not in str(error.value) and "abcd" not in str(error.value)


def test_the_app_gets_its_own_user_in_the_same_project() -> None:
    url = reader_url(target_conninfo(COPIED, PASSWORD), "new")
    assert url == f"postgresql://ntsb_reader.abcd:new@{POOLER}:5432/postgres?sslmode=require"


def test_the_env_file_keeps_its_lines_and_gets_one_reader(tmp_path: Path) -> None:
    env = tmp_path / "deploy.env"
    env.write_text(f"DEPLOY_DATABASE_URL={COPIED}\nDEPLOY_DATABASE_PASSWORD='{PASSWORD}'\n")
    for url in ("postgresql://first", "postgresql://second"):
        save_reader(env, url)
    admin, reader = read_target(env)
    assert reader == "postgresql://second" and env.read_text().count("READER_") == 1
    assert conninfo_to_dict(admin)["password"] == PASSWORD
    assert env.stat().st_mode & 0o777 == 0o600


def test_without_a_dump_nothing_is_asked(tmp_path: Path) -> None:
    env = tmp_path / "deploy.env"
    env.write_text(f"DEPLOY_DATABASE_URL={COPIED}\nDEPLOY_DATABASE_PASSWORD='{PASSWORD}'\n")
    with pytest.raises(DeployError, match="no dump yet"):
        run(["load"], env, tmp_path, lambda prompt: pytest.fail("asked"))
