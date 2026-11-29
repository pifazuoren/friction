from contextlib import closing
import sqlite3
from uuid import UUID

import pytest

from export_formal_week_sqlite import archive


def test_export_preserves_only_eligible_people_experiments_and_metadata(tmp_path):
    source, out = tmp_path / "native.sqlite", tmp_path / "study.sqlite"
    uid, other = (UUID(int=i) for i in (1, 2))

    def status(u):
        return "as_" + str(u).replace("-", "_") + "_mvp_status"

    with closing(sqlite3.connect(source)) as db:
        db.execute(
            "CREATE TABLE as_experiment(id, name, num_day,status,cur_day,cur_t,input_tokens,output_tokens,"
            "created_at,updated_at,config)"
        )
        for u in (uid, other):
            db.execute(
                "INSERT INTO as_experiment VALUES (?, 'name',7,1,7,1,5,1,'start','end','private test config')",
                (u.hex,),
            )
            db.execute(f"CREATE TABLE {status(u)}(agent_id, day, t)")
            db.executemany(f"INSERT INTO {status(u)} VALUES(?,7,1)", [(1,), (2,)])
        db.commit()
    scope = ({str(uid): [101, "world"]}, {str(uid): [(7, [1, 2])]}, {"101": "example"})
    receipt = archive(source, out, *scope)
    assert receipt["verified_resident_days"] == 2
    assert archive(source, out, *scope) == receipt
    with closing(sqlite3.connect(out)) as db:
        assert db.execute("SELECT id FROM as_experiment").fetchall() == [(uid.hex,)]
        assert "config" not in [r[1] for r in db.execute("PRAGMA table_info(as_experiment)")]
        assert status(other) not in [r[0] for r in db.execute("SELECT name FROM sqlite_master")]
    bad = tmp_path / "bad.sqlite"
    with pytest.raises(ValueError, match="resident/day mismatch"):
        archive(source, bad, scope[0], {str(uid): [(7, [1])]}, scope[2])
    assert not bad.exists()
