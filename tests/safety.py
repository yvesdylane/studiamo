"""Tests only ever run on a test database (#84).

Every suite imports this first (through tests.harness). It loads .env, uses
TEST_DATABASE_URL instead of DATABASE_URL when it is set, and stops before
anything touches a database unless the database's name ends in _test or _ci
(CI uses studiamo_ci). A Supabase host is always refused.

Make a local one once:
    createdb studiamo_test
and put in .env:
    TEST_DATABASE_URL=postgresql://<user>:<password>@localhost:5432/studiamo_test
"""

from __future__ import annotations

import os
import re
import sys

from dotenv import load_dotenv
from sqlalchemy.engine import make_url

SAFE_NAME = re.compile(r"_(test|ci)$")


def target(env: dict[str, str]) -> tuple[str | None, str | None]:
    """(database name, host) that Db.from_env would connect to with this environment."""
    url = env.get("DATABASE_URL")
    if url:
        u = make_url(url)
        return u.database, u.host
    if env.get("SUPABASE_URL") and env.get("SUPABASE_DB_PASSWORD"):
        return "postgres", "supabase.co"
    return env.get("DB_NAME", "postgres"), env.get("DB_HOST", "localhost")


def problem(env: dict[str, str]) -> str | None:
    """Why the tests may not run against this environment's database, or None."""
    name, host = target(env)
    if host and "supabase" in host:
        return f"the database is on Supabase ({host})"
    if not name or not SAFE_NAME.search(name):
        return f"the database {name!r} does not end in _test or _ci"
    return None


def use_test_database() -> None:
    load_dotenv()
    test_url = os.environ.get("TEST_DATABASE_URL")
    if test_url:
        os.environ["DATABASE_URL"] = test_url
    why = problem(dict(os.environ))
    if why:
        sys.exit("Refusing to run the tests: " + why + ".\n"
                 "The tests create and delete data. Point them at a test database:\n"
                 "    createdb studiamo_test\n"
                 "    TEST_DATABASE_URL=postgresql://<user>:<password>@localhost:5432/studiamo_test   (in .env)")


use_test_database()
