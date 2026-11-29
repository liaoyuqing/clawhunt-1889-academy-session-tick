"""Produce the PostgreSQL 16 migration evidence under docs/checks/.

    ACADEMY_TEST_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:<port>/<db> \
        python scripts/evidence_pg.py

Runs the real Alembic chain against a throwaway PostgreSQL 16 database:

1. print the server version (must be 16.x);
2. "alembic upgrade head" and capture its original output;
3. list the created tables and the recorded revision;
4. prove the idempotency ledger UNIQUE(session_id, from_status, to_status) is
   enforced by PostgreSQL (a duplicate insert raises IntegrityError);
5. "alembic downgrade -1" and capture its original output, then confirm the
   business tables are gone.

No credentials are read from or written to the file; the URL comes only from
ACADEMY_TEST_DATABASE_URL.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for candidate in (str(ROOT), str(ROOT / "scripts")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from testdb import _create_pg_database, _drop_pg_database, control_url

OUT = ROOT / "docs" / "checks"


def _alembic(action: str, url: str) -> str:
    env = dict(os.environ)
    env["ACADEMY_DATABASE_URL"] = url
    proc = subprocess.run(
        [sys.executable, "-m", "alembic"] + action.split(),
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    return "$ python -m alembic " + action + "\n" + proc.stdout + proc.stderr


def main() -> int:
    control = control_url()
    if control is None:
        raise SystemExit("ACADEMY_TEST_DATABASE_URL is required")
    OUT.mkdir(parents=True, exist_ok=True)
    name, url = _create_pg_database(control)
    engine = create_engine(url, future=True)
    lines: list[str] = []
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SELECT version()")).scalar()
        lines.append("PostgreSQL backend: " + version.split(" on ")[0])
        lines.append("")

        lines.append(_alembic("upgrade head", url).rstrip())
        lines.append("")

        names = sorted(inspect(engine).get_table_names())
        lines.append("tables after upgrade head: " + ", ".join(names))
        with engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        lines.append("alembic_version: " + str(rev))
        lines.append("")

        # Prove the ledger UNIQUE constraint is enforced by PostgreSQL.
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO academy_course "
                    "(id, org_id, site_id, title, status, created_at, updated_at) "
                    "VALUES ('c1','o1','s1','Fictional course','published',"
                    "CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO academy_session "
                    "(id, org_id, site_id, course_id, title, status, signup_open_at, "
                    "signup_close_at, start_at, end_at, capacity, waitlist_capacity, "
                    "enrolled_count, waitlist_count, row_version, created_at, updated_at) "
                    "VALUES ('s1','o1','s1','c1','Fictional session','scheduled',"
                    "CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,"
                    "10,5,0,0,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
        ledger_insert = (
            "INSERT INTO academy_session_transition "
            "(id, org_id, site_id, session_id, from_status, to_status, reason, "
            "occurred_at, tick_id, created_at, updated_at) "
            "VALUES (:id,'o1','s1','s1','scheduled','signup_open','signup_open_at',"
            "CURRENT_TIMESTAMP,'t1',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
        )
        enforced = False
        with engine.begin() as conn:
            conn.execute(text(ledger_insert), {"id": "tr1"})
            try:
                conn.execute(text(ledger_insert), {"id": "tr2"})
            except IntegrityError:
                enforced = True
        lines.append(
            "ledger UNIQUE(session_id, from_status, to_status) enforced: "
            + ("YES (duplicate insert rejected)" if enforced else "NO")
        )
        lines.append("")

        lines.append(_alembic("downgrade -1", url).rstrip())
        lines.append("")
        names_after = sorted(inspect(engine).get_table_names())
        lines.append("tables after downgrade -1: " + (", ".join(names_after) or "(none)"))
    finally:
        engine.dispose()
        _drop_pg_database(control, name)

    text_out = "\n".join(lines) + "\n"
    (OUT / "pg16-migrations.log").write_text(text_out, encoding="utf-8")
    print(text_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
