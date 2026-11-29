import json
import sqlite3

import pytest

from certify_clinic_prefix import certify, checkpoint_facts, verify_checkpoint, verify_origin
from proto.agent_checkpoint import FORMAT as AGENT_FORMAT, _encode
from proto.world_checkpoint import FORMAT, _digest
from run_clinic_delay_week import CERT, SOURCE, confirmed_replay


def checkpoint_fixture(count):
    """Build a small in-memory codec fixture. It carries no native SQLite or source-run certificate."""
    cohort, actors, rows, assignments = [], [], [], []
    helpers = [1000+rank for rank in range(count)]
    mapped = {'bundle_hash':'a'*16, 'device_mapping_hash':'b'*16}
    for rank, helper in enumerate(helpers, 1):
        agent, device = rank*2, f'device-{rank}'
        binding = dict(agent_id=agent, profile_id=agent, selected_rank=rank, device_id=device)
        cohort.append(binding)
        mapping = {**mapped, **{k:v for k,v in binding.items() if k != 'profile_id'}}
        family = dict(requester_agent_id=agent, helper_agent_id=helper)
        for day in (1,2,3):
            habit = dict(device_id=device, last_updated_day=day, last_updated_hour=23, replay_days=list(range(1,day+1)),
                         total_hours_seen=24*day, active_by_hour={str(h):{'seen':day} for h in range(24)}, active_hours=0)
            snapshot = (dict(agent_id=agent, selected_rank=rank, device_id=device, completed_replay_days=[1,2,3],
                             created_at_talkingdata_day=3, created_at_hour=23, app_entry_habit_memory=habit)
                        if day == 3 else {})
            state = dict(proto_app_entry_replay_mapping_audit=mapping, proto_app_entry_habit_memory=habit,
                         proto_app_entry_rollout_rows_json=[], proto_app_entry_rollout_error_rows_json=[],
                         proto_day4_replay_snapshot=snapshot)
            rows.append([agent, day, 1, json.dumps(state)])
        native = dict(id=agent, family_helper_agent_id=helper, proto_app_entry_replay_device_id=device,
                      proto_app_entry_replay_selected_rank=rank, **state,
                      support_helper_mapping_audit=dict(status='mapped', older_agent_count=count, helper_agent_count=count,
                                                        mapped_count=count, **family))
        assignments.append((agent,'DigitalHelplessnessAgent',helpers,101,native))
        assignments.append((helper,'FamilyHelperAgent',[],None,dict(id=helper,relationship_profiles={str(agent):family})))
    for agent, role, registry, seed, fields in assignments:
        actors.append(dict(version=AGENT_FORMAT, id=agent, role=role, helper_ids=registry, pair_seed=seed,
                           status={k:_encode(v) for k,v in fields.items()}, status_order=list(fields),
                           stream={},kv_documents={},kv_vectors=[],stream_vectors=[],context={},counters={},
                           gather_query={},gather_results={}))
    runtime = dict(proto_hourly_intention_mode='opportunity_v1', proto_paired_environment_seed=101,
                   proto_app_entry_replay_bundle_path='a'*64, proto_app_entry_replay_device_path='b'*64)
    design = dict(source_sha256='c'*64, profiles_sha256='d'*64, runtime=runtime,
                  settings=dict(AGENT_COUNT=str(count),WORLD_NAME='baseline_low_friction',
                                ECONOMY_BLOCK_ENABLED='0',EVENT_DECISION_INTERVAL_MINUTES='60'))
    data = dict(version=FORMAT, design=design, parent_group='unit-fixture', actors=actors,
                actor_order=[a['id'] for a in actors], city={str(a['id']):{'person':{'motion':{}}} for a in actors},
                engine=dict(steps=72,tick=259201,environment={},context={},aoi_messages=[],pending=[],received=[]),
                cursors={'interview':None,'survey':None}, worker={'version':AGENT_FORMAT}, experiment_rng=[3,[],None],
                prefix=dict(columns=['agent_id','day','t','status_json'],rows=rows))
    checkpoint = dict(data=data,sha256=_digest(data))
    return cohort, checkpoint


@pytest.mark.parametrize('count', [1,10,27,30])
def test_verifies_nonconsecutive_residents_and_family_ids_from_native_roles(count):
    cohort, checkpoint = checkpoint_fixture(count)
    facts = checkpoint_facts(cohort, checkpoint)
    receipt = {**facts, 'sqlite_prefix_exact_match':True, 'frozen_source_and_input_hashes_match':True}
    assert verify_checkpoint(cohort, checkpoint, receipt) == tuple(range(2, count*2+1, 2))
    assert facts['hours'] == 72*count and facts['prefix_daily'] == 3*count
    for key, wrong in [('profiles_sha256','other'),('reciprocal_family_links',0),('hours',72*count+1)]:
        with pytest.raises(ValueError):
            verify_checkpoint(cohort, checkpoint, {**receipt, key:wrong})


@pytest.mark.parametrize('defect', ['rank', 'profile', 'device', 'helper', 'hour', 'early_rollout', 'count'])
def test_rejects_incomplete_or_mixed_origins_even_with_a_recomputed_archive_digest(defect):
    cohort, cp = checkpoint_fixture(2)
    data = cp['data']
    if defect == 'rank':
        cohort[1]['selected_rank'] = cohort[0]['selected_rank']
    elif defect == 'profile':
        cohort[0]['profile_id'] = cohort[1]['profile_id']
    elif defect == 'device':
        cohort[0]['device_id'] = 'from-another-run'
    elif defect == 'helper':
        data['actors'][0]['status']['family_helper_agent_id'] = data['actors'][2]['status']['family_helper_agent_id']
    elif defect == 'count':
        data['design']['settings']['AGENT_COUNT'] = '27'
    else:
        row = data['prefix']['rows'][0]
        state = json.loads(row[-1])
        if defect == 'hour':
            state['proto_app_entry_habit_memory']['active_by_hour']['23']['seen'] = 0
        else:
            state['proto_app_entry_rollout_rows_json'] = [{'day':4}]
        row[-1] = json.dumps(state)
    cp['sha256'] = _digest(data)
    with pytest.raises(ValueError):
        checkpoint_facts(cohort, cp)


def test_real_ten_person_source_and_reply_recording_remain_compatible(tmp_path):
    if not (CERT/'day3.json').is_file() or not (SOURCE/'resolved_config.json').is_file():
        pytest.skip('Private ten-person native archive is not installed')
    cp, cert, cfg = verify_origin(SOURCE, CERT, 10)
    assert cert['hours'] == 720 and len(cfg['cohort']) == 10
    receipt = json.loads((SOURCE/'day4_model_replies.json').read_bytes())
    assert confirmed_replay(CERT, cp['sha256'], 10, receipt['verified_model_exchanges'])
    with pytest.raises(ValueError, match='Requested population'):
        verify_origin(SOURCE, CERT, 27)
    for name in ('day3.json','day3-prefix-check.json'):
        (tmp_path/name).symlink_to(CERT/name)
    # An empty but internally consistent recording belongs to a different origin.
    (tmp_path/'answers.jsonl').write_text(json.dumps({'completed_requests':0,'records_sha256':_digest([])}))
    with pytest.raises(ValueError, match='Reply tape'):
        verify_origin(SOURCE, tmp_path)


def test_certificate_is_not_written_for_an_incomplete_native_sqlite_export(tmp_path):
    if not (CERT/'day3.json').is_file() or not (SOURCE/'resolved_config.json').is_file():
        pytest.skip('Private ten-person native archive is not installed')
    folder = tmp_path/'certificate'
    folder.mkdir()
    for filename in ('day3.json', 'answers.jsonl'):
        (folder/filename).symlink_to(CERT/filename)
    data = json.loads((folder/'day3.json').read_bytes())['data']
    prefix = data['prefix']
    table = 'as_' + data['parent_exp'].replace('-','_') + '_mvp_status'
    database = tmp_path/'deliberately-incomplete.sqlite'
    with sqlite3.connect(database) as db:
        db.execute(f'CREATE TABLE {table} ({",".join(prefix["columns"])})')
        columns = ','.join('?' for _ in prefix['columns'])
        db.executemany(f'INSERT INTO {table} VALUES ({columns})', prefix['rows'][:-1])
    with pytest.raises(ValueError, match='SQLite exports differ'):
        certify(SOURCE, folder, database)
    assert not (folder/'day3-prefix-check.json').exists()
