import csv
import io
import json
from pathlib import Path
from shutil import copytree
from subprocess import CompletedProcess
import sys
from zipfile import ZipFile

import pytest

import run_social_memory_week as week
from check_social_memory_run import check_cohort_mapping, empty_report, summarize_residents


def write_rows(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def bundle(device, day, hour):
    active = hour == 15
    context = "communication_social_context"
    return dict(device_id=device, day_index=day, hour=hour, active=int(active),
                active_event_app_exposures=int(active), app_context_counts_json=json.dumps({context: 1} if active else {}),
                primary_context=context if active else "no_app_context", source="synthetic")


@pytest.fixture(scope="module")
def panel(tmp_path_factory):
    folder = tmp_path_factory.mktemp("weekly-panel")
    prefix = "talkingdata_elderly_30_"
    profiles = folder / "residents.json"
    profiles.write_text(json.dumps([{"id": 100 + 3 * rank} for rank in range(1, 31)], indent=2))
    devices = folder / (prefix + "selected_devices.csv")
    write_rows(devices, [dict(selected_rank=rank, device_id=f"case-{rank}") for rank in range(30, 0, -1)])
    reference = folder / (prefix + "reference_hourly_bundle_day1_3.csv")
    heldout = folder / (prefix + "validation_hourly_bundle_day4_7.csv")
    for path, days in ((reference, range(1, 4)), (heldout, range(4, 8))):
        write_rows(path, [bundle(f"case-{rank}", day, hour) for rank in range(1, 31) for day in days for hour in range(24)])
    return folder


@pytest.fixture
def launch(monkeypatch, tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    (output / "agentsociety-sim-oss").touch(mode=0o700)
    (output / "map.pb").touch()
    (output / "prior.json").write_text("{}")
    monkeypatch.setattr(week, "DATA", output)
    monkeypatch.setitem(week.SETTINGS, "MAP_FILE_PATH", str(output / "map.pb"))
    monkeypatch.setitem(week.SETTINGS, "PROTO_TASK_OCCURRENCE_PRIOR_PATH", str(output / "prior.json"))
    monkeypatch.setattr(week.os, "environ", week.os.environ.copy())
    monkeypatch.setattr(week.os, "umask", lambda _: None)
    monkeypatch.setattr(week, "getpass", lambda _: pytest.fail("unexpected model credential request"))
    monkeypatch.setattr(week.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected simulation launch"))
    monkeypatch.chdir(tmp_path)

    def run(*flags):
        monkeypatch.setattr(sys, "argv", ["week", *map(str, flags)])
        week.main()

    return run


@pytest.mark.parametrize("count", [1, 10, 27, 30])
def test_offline_week_checks_every_selected_device_without_creating_run(launch, panel, count, capsys):
    launch("--agents", count, "--profiles", panel / "residents.json", "--data-dir", panel,
           "--days", 7, "--scheduled-login", "--check")
    out = capsys.readouterr().out
    assert f"{count * 72} 个回放小时" in out and f"{count * 96} 个设备时点，供运行后评分" in out
    mode = "legacy" if count == 1 else "opportunity_v1"
    assert f"小时决策模式 {mode}" in out
    assert not (week.DATA / "runs").exists()


@pytest.mark.parametrize("count", [0, 31])
def test_cli_rejects_out_of_range_before_provider_or_simulator(launch, count):
    with pytest.raises(SystemExit) as error:
        launch("--agents", count, "--check")
    assert error.value.code == 2


def test_missing_heldout_hour_on_last_selected_device_aborts_preflight(launch, panel, tmp_path, capsys):
    folder = copytree(panel, tmp_path / "panel")
    heldout, = folder.glob("*validation_hourly*")
    lines = heldout.read_text().splitlines()
    assert lines[-1].startswith("case-30,7,23,")
    heldout.write_text("\n".join(lines[:-1]) + "\n")
    with pytest.raises(SystemExit) as error:
        launch("--agents", 30, "--profiles", folder / "residents.json", "--data-dir", folder, "--days", 7, "--check")
    assert error.value.code == 2 and "Missing 1 held-out device hours" in capsys.readouterr().err
    assert not (week.DATA / "runs").exists()


def test_weekly_reference_file_cannot_hide_day_four_under_a_reference_filename(launch, panel, tmp_path, capsys):
    folder = copytree(panel, tmp_path / "panel")
    reference, = folder.glob("*reference_hourly*")
    devices, = folder.glob("*selected_devices*")
    with reference.open("a", newline="") as stream:
        row = bundle("case-30", 4, 0)
        csv.DictWriter(stream, fieldnames=row).writerow(row)
    # Other callers can still select D1–3 when their source is a full week.
    replay = week.get_replay_source(bundle_path=str(reference), device_mapping_path=str(devices), replay_days=(1, 2, 3))
    assert len(replay.selected_devices) == 30
    with pytest.raises(SystemExit) as error:
        launch("--agents", 2, "--profiles", folder / "residents.json", "--data-dir", folder, "--days", 7, "--check")
    assert error.value.code == 2 and "reference days 1–3 only" in capsys.readouterr().err
    assert not (week.DATA / "runs").exists()


def test_resumed_week_inherits_number_and_checks_input_bytes(launch, panel, tmp_path, capsys):
    from proto.world_checkpoint import FORMAT, _digest
    folder = copytree(panel, tmp_path / "panel")
    profiles = folder / "residents.json"
    devices, = folder.glob("*selected_devices.csv")
    replay, = folder.glob("*reference_hourly*")
    data = {"version": FORMAT, "design": {"settings": {"AGENT_COUNT": "2"},
            "profiles_sha256": week.file_sha256(profiles), "runtime": {
                "proto_app_entry_replay_device_path": week.file_sha256(devices),
                "proto_app_entry_replay_bundle_path": week.file_sha256(replay)}}}
    checkpoint = tmp_path / "day3.json"
    checkpoint.write_text(json.dumps({"sha256": _digest(data), "data": data}))
    flags = ("--resume-day3", checkpoint, "--scheduled-login", "--paired-environment-seed", 101,
             "--profiles", profiles, "--data-dir", folder, "--check")
    launch(*flags)
    assert "144 个回放小时" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        launch(*flags, "--agents", 3)
    assert "checkpoint contains 2 residents" in capsys.readouterr().err
    profiles.write_bytes(profiles.read_bytes() + b"\n")
    with pytest.raises(SystemExit):
        launch(*flags)
    assert "differs from the day-3 checkpoint" in capsys.readouterr().err


def test_natural_subset_scores_all_bound_devices_from_frozen_shuffled_inputs(launch, panel, tmp_path, monkeypatch):
    source = copytree(panel, tmp_path / "panel")
    original = next(source.glob("*reference_hourly*")).read_bytes()
    profiles = (source / "residents.json").read_bytes()
    monkeypatch.setenv("LLM_API_KEY", "local-test-placeholder")

    class FinishedWorld:
        def __init__(self, args, **kwargs):
            folder = Path(args[args.index("--analysis-dir") + 1])
            group = folder.name
            (folder / f"exp_group_manifest_{group}.json").write_text("[]")
            rows = [dict(bundle(f"case-{i}", d, 15), talkingdata_day=d, uses_validation_data=0)
                    for d in range(4, 8) for i in (1, 2)]
            write_rows(folder / f"app_entry_rollout_hourly_{group}.csv", rows)
            for path in source.iterdir():
                path.unlink()  # Nothing after model initialization may depend on these source paths.
            self.stdout = io.StringIO()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def wait(self):
            return 0

    def accept_export(args):
        folder = Path(args[args.index("--run-dir") + 1])
        if Path(args[1]).name == "check_social_memory_run.py":
            assert args[args.index("--expected-agents") + 1] == "2"
            (folder / "acceptance.json").write_text('{"run_complete":true}')
        else:
            assert Path(args[1]).name == "analysis_five_day_cohort.py"
            assert Path(args[args.index("--heldout") + 1]) == folder / "inputs/heldout.csv"
        return CompletedProcess(args, 0)

    monkeypatch.setattr(week.subprocess, "Popen", FinishedWorld)
    monkeypatch.setattr(week.subprocess, "run", accept_export)
    launch("--agents", 2, "--profiles", Path("panel/residents.json"), "--data-dir", Path("panel"),
           "--days", 7, "--history-shuffle-seed", 101)
    run, = (week.DATA / "runs/social_memory_7d").iterdir()
    snapshot = json.loads((run / "resolved_config.json").read_text())
    frozen = run / "inputs"
    assert (frozen / "profiles.json").read_bytes() == profiles
    assert (frozen / "original_replay.csv").read_bytes() == original != (frozen / "replay.csv").read_bytes()
    assert snapshot["input_sha256"] == {path.name: week.file_sha256(path) for path in frozen.iterdir()}
    assert snapshot["profiles_sha256"] == week.file_sha256(frozen / "profiles.json")
    assert snapshot["runtime"]["proto_app_entry_replay_bundle_path"] == str(frozen / "replay.csv")
    assert [p["agent_id"] for p in snapshot["cohort"]] == [103, 106]
    with ZipFile(run / "experiment_source.zip") as archive:
        assert "examples/digital_friction_mvp/experiment_cohort.py" in archive.namelist()
    for day in range(4, 8):
        with (run / f"scores/day{day}/summary.csv").open(encoding="utf-8-sig") as stream:
            scores = list(csv.DictReader(stream))
        assert {s["device_id"] for s in scores} == {"", "case-1", "case-2"}
        assert {int(s["expected_hours"]) for s in scores if s["level"] == "all"} == {48}
    replays = {str(p["agent_id"]): dict(p, replay_bundle_hash=snapshot["reference_hash"],
                                        device_mapping_hash=snapshot["device_mapping_hash"]) for p in snapshot["cohort"]}
    relocated = tmp_path / "relocated"
    copytree(frozen, relocated / "inputs")
    check_cohort_mapping(relocated, snapshot, replays, 2)
    (relocated / "inputs/heldout.csv").write_bytes(b"changed")
    with pytest.raises(ValueError, match="frozen input checksums"):
        check_cohort_mapping(relocated, snapshot, replays, 2)


def test_natural_cohort_denominators_exclude_scheduled_opportunities():
    people = {str(i): empty_report("test") for i in range(1, 28)}
    report = empty_report("test")
    summarize_residents(report, people, 96, scheduled=False)
    assert report["hourly_intention"]["expected_scheduled_login_opportunities"] == 0
    assert report["replay"]["expected_hours"] == 1944
    assert report["rollout"]["expected_hours"] == 2592
