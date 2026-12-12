"""The tests refuse to run on a real database (#84): only databases named
*_test or *_ci, never a Supabase host. Needs no database itself.

    uv run python -m tests.test_test_safety
"""

from __future__ import annotations

import subprocess
import sys

from tests.harness import Checks
from tests.safety import problem


def main() -> int:
    t = Checks()
    t.section("which databases the tests accept")
    t.check("a local _test database", problem({"DATABASE_URL": "postgresql://u:p@localhost:5432/studiamo_test"}) is None)
    t.check("the CI database (_ci)", problem({"DATABASE_URL": "postgresql://u:p@localhost:5432/studiamo_ci"}) is None)
    t.check("refused: the development database", problem({"DATABASE_URL": "postgresql://u:p@localhost:5432/studiamo"}) is not None)
    t.check("refused: Supabase, even named _test",
            problem({"DATABASE_URL": "postgresql://postgres:p@aws-0-eu.pooler.supabase.com:5432/studiamo_test"}) is not None)
    t.check("refused: Supabase through SUPABASE_URL", problem({"SUPABASE_URL": "https://abc.supabase.co", "SUPABASE_DB_PASSWORD": "x"}) is not None)
    t.check("refused: the default 'postgres' database (DB_* parts, nothing set)", problem({}) is not None)
    t.check("DB_* parts named _test are accepted", problem({"DB_NAME": "studiamo_test", "DB_HOST": "localhost"}) is None)
    t.check("refused: a name that only contains 'test'", problem({"DATABASE_URL": "postgresql://u:p@localhost/test_prod"}) is not None)

    t.section("a suite really stops")
    env = {"PATH": "/usr/bin:/bin", "DATABASE_URL": "postgresql://u:p@localhost:5432/studiamo", "TEST_DATABASE_URL": "", "HOME": "/tmp"}
    r = subprocess.run([sys.executable, "-c", "import tests.harness"], env=env, capture_output=True, text=True, cwd=".")
    t.check("importing the harness on a real database exits with a message",
            r.returncode != 0 and "Refusing to run the tests" in r.stderr, (r.returncode, r.stderr[-300:]))
    env["TEST_DATABASE_URL"] = "postgresql://u:p@localhost:5432/studiamo_test"
    r = subprocess.run([sys.executable, "-c", "import tests.harness"], env=env, capture_output=True, text=True, cwd=".")
    t.check("TEST_DATABASE_URL takes over and is accepted", r.returncode == 0, r.stderr[-300:])
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
