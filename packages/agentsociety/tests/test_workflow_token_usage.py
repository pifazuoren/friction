"""Terminal workflows must persist completed calls even when there is no subsequent simulation step."""

import asyncio
from datetime import datetime, timezone
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest


@pytest.mark.parametrize("fails_after_survey", [False, True])
def test_completing_a_survey_after_last_step_flushes_usage_once(tmp_path, fails_after_survey):
    # The example test suite replaces gRPC/protobuf in its interpreter. Run the actual native engine in isolation.
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(tmp_path), str(int(fails_after_survey))],
        check=True,
    )


async def exercise(tmp_path, fails_after_survey):
    from agentsociety.configs import WorkflowType
    from agentsociety.llm.llm import LLM
    from agentsociety.simulation.simulationengine import SimulationEngine
    from agentsociety.simulation.type import ExperimentStatus
    from agentsociety.storage.database import DatabaseConfig, DatabaseWriter
    from agentsociety.storage.type import StorageExpInfo

    uid = str(uuid4())
    config = DatabaseConfig()
    writer = DatabaseWriter("test", uid, config, str(tmp_path))
    await writer.init()
    now = datetime.now(timezone.utc)
    engine = object.__new__(SimulationEngine)
    engine._database_writer = writer
    engine._exp_info = StorageExpInfo(
        id=uid,
        tenant_id="test",
        name="usage",
        num_day=1,
        status=0,
        cur_day=1,
        cur_t=1.0,
        config="{}",
        error="",
        input_tokens=0,
        output_tokens=0,
        created_at=now,
        updated_at=now,
    )
    engine._llm = object.__new__(LLM)
    engine._llm._log_list = [{"input_tokens": 30, "output_tokens": 4}]
    (previous,) = engine._collect_llm_log()
    assert previous == {"input_tokens": 30, "output_tokens": 4}
    engine._save_context = lambda: None

    async def residents(_):
        return [1, 2]

    async def survey(_, ids):
        assert ids == [1, 2]
        engine.llm.get_log_list().extend(
            [{"input_tokens": 15, "output_tokens": 2}, {"input_tokens": 20, "output_tokens": 3}]
        )
        if fails_after_survey:
            raise ValueError("survey callback failed after replies arrived")

    engine._extract_target_agent_ids = residents
    engine.send_survey = survey
    engine._config = SimpleNamespace(
        env=SimpleNamespace(db=config),
        exp=SimpleNamespace(
            workflow=[
                SimpleNamespace(
                    type=WorkflowType.SURVEY,
                    target_agent="residents",
                    survey="acceptance",
                    description="last",
                )
            ]
        ),
    )
    try:
        if fails_after_survey:
            with pytest.raises(RuntimeError, match="failed after replies"):
                await engine.run()
            expected = ExperimentStatus.ERROR
        else:
            result = await engine.run()
            assert [(e["input_tokens"], e["output_tokens"]) for e in result.llm_log] == [(15, 2), (20, 3)]
            expected = ExperimentStatus.FINISHED
        assert engine._collect_llm_log() == []
        await engine._save_exp_info()
        with sqlite3.connect(tmp_path / "sqlite.db") as db:
            (row,) = db.execute("SELECT input_tokens, output_tokens, status FROM as_experiment")
        assert row == (65, 9, expected.value)
    finally:
        await writer._engine.dispose()


if __name__ == "__main__":
    asyncio.run(exercise(Path(sys.argv[1]), bool(int(sys.argv[2]))))
