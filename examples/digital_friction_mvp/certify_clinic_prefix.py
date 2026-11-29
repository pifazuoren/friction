"""Verify a native clinic-study origin against its frozen inputs and SQLite daily exports."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from experiment_cohort import resident_ids, validate_bindings
from proto.agent_checkpoint import FORMAT as AGENT_FORMAT, _decode
from proto.app_entry.bundle_loader import get_replay_source
from proto.app_entry.habit_memory import update_habit_memory_from_bundle
from proto.branch_replies import BranchReplies
from proto.world_checkpoint import FORMAT, _digest, _file_digest, _write_new

ROOT = Path(__file__).resolve().parents[2]
DAYS = (1, 2, 3)
STEPS = len(DAYS) * 24
CERTIFICATE = 'day3-prefix-check.json'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_bytes())


def daily_states(prefix, ids):
    columns = prefix['columns']
    states = {}
    for row in prefix['rows']:
        require(len(row) == len(columns), 'Invalid native daily export')
        record = dict(zip(columns, row))
        key = record['agent_id'], record['day']
        require(key not in states and record['t'] == 1, 'Duplicate or off-clock daily export')
        states[key] = json.loads(record['status_json'])
    require(set(states) == {(i, day) for i in ids for day in DAYS}, 'Missing or extra resident/day in checkpoint')
    return states


def checkpoint_facts(cohort, checkpoint):
    ids = resident_ids(cohort)
    n = len(ids)
    data = checkpoint['data']
    design = data['design']
    runtime = design['runtime']
    require(checkpoint['sha256'] == _digest(data) and data['version'] == FORMAT, 'Invalid native D3 checkpoint digest or version')
    require(data['worker']['version'] == AGENT_FORMAT and len(data['experiment_rng']) == 3 and
            {'context','environment','aoi_messages','pending','received'} <= data['engine'].keys() and
            {'interview','survey'} <= data['cursors'].keys(), 'Missing native engine, worker or random state')
    require(data['engine']['steps'] == STEPS and data['engine']['tick'] == STEPS * 3600 + 1 and
            design['settings']['AGENT_COUNT'] == str(n) and
            design['settings']['WORLD_NAME'] == 'baseline_low_friction' and design['settings']['ECONOMY_BLOCK_ENABLED'] == '0' and
            design['settings']['EVENT_DECISION_INTERVAL_MINUTES'] == '60' and runtime['proto_hourly_intention_mode'] == 'opportunity_v1',
            'Checkpoint clock, baseline environment or declared population differs')
    actors = {row['id']:row for row in data['actors']}
    require(len(actors) == len(data['actors']) == 2 * n and list(actors) == data['actor_order'] and
            {str(i) for i in actors} == set(data['city']) and
            all(isinstance(v.get('person', {}).get('motion'), dict) for v in data['city'].values()),
            'Invalid actor order or native city population')
    for actor in actors.values():
        require(actor['version'] == AGENT_FORMAT and set(actor['status_order']) == set(actor['status']) and
                len(actor['status_order']) == len(actor['status']) and
                {'stream','kv_documents','kv_vectors','stream_vectors','context','counters','gather_query','gather_results'} <= actor.keys(),
                'Incomplete native actor memory')
    helpers = {i for i, row in actors.items() if row['role'] == 'FamilyHelperAgent'}
    require({i for i, row in actors.items() if row['role'] == 'DigitalHelplessnessAgent'} == set(ids) and
            len(helpers) == n, 'Resident/helper roles differ from the source cohort')
    daily = daily_states(data['prefix'], ids)
    linked = set()
    active_hours = 0
    for person in cohort:
        i, rank, device = person['agent_id'], person['selected_rank'], person['device_id']
        actor = actors[i]
        status = actor['status']
        helper = status['family_helper_agent_id']
        require(status['id'] == i and helper in helpers and helper not in linked and set(actor['helper_ids']) == helpers and
                actor['pair_seed'] == runtime['proto_paired_environment_seed'], 'Invalid native resident/helper binding or paired seed')
        family = _decode(actors[helper]['status']['relationship_profiles'])
        mapping = _decode(status['support_helper_mapping_audit'])
        require(actors[helper]['status']['id'] == helper and set(family) == {str(i)} and
                family[str(i)]['requester_agent_id'] == mapping['requester_agent_id'] == i and
                family[str(i)]['helper_agent_id'] == mapping['helper_agent_id'] == helper and
                mapping['status'] == 'mapped' and
                mapping['older_agent_count'] == mapping['helper_agent_count'] == mapping['mapped_count'] == n,
                'Missing reciprocal family link')
        linked.add(helper)
        audit = _decode(status['proto_app_entry_replay_mapping_audit'])
        require(audit['agent_id'] == i and audit['selected_rank'] == status['proto_app_entry_replay_selected_rank'] == rank and
                audit['device_id'] == status['proto_app_entry_replay_device_id'] == device and
                audit['bundle_hash'] == runtime['proto_app_entry_replay_bundle_path'][:16] and
                audit['device_mapping_hash'] == runtime['proto_app_entry_replay_device_path'][:16],
                'Checkpoint device or rank differs from the archived binding')
        for day in DAYS:
            state = daily[i, day]
            habit = state['proto_app_entry_habit_memory']
            require(state['proto_app_entry_replay_mapping_audit'] == audit and habit['device_id'] == device and
                    habit['last_updated_day'] == day and habit['last_updated_hour'] == 23 and
                    habit['replay_days'] == list(range(1, day+1)) and habit['total_hours_seen'] == day*24 and
                    all(habit['active_by_hour'][str(h)]['seen'] == day for h in range(24)) and
                    state['proto_app_entry_rollout_rows_json'] == state['proto_app_entry_rollout_error_rows_json'] == [],
                    'Missing replay hours or generated activity in the daily prefix')
        snapshot = _decode(status['proto_day4_replay_snapshot'])
        require(snapshot == state['proto_day4_replay_snapshot'] and snapshot['agent_id'] == i and
                snapshot['device_id'] == device and snapshot['selected_rank'] == rank and
                snapshot['completed_replay_days'] == list(DAYS) and snapshot['created_at_talkingdata_day'] == 3 and
                snapshot['created_at_hour'] == 23 and
                snapshot['app_entry_habit_memory'] == habit == _decode(status['proto_app_entry_habit_memory']) and
                status['proto_app_entry_rollout_rows_json'] == status['proto_app_entry_rollout_error_rows_json'] == [],
                'Resident memory differs from the recorded Day 3 boundary')
        active_hours += habit['active_hours']
    return dict(group=data['parent_group'], archive=checkpoint['sha256'], source=design['source_sha256'],
                residents=n, families=n, reciprocal_family_links=len(linked), steps=STEPS, prefix_daily=len(daily),
                zero_generated_hours_at_checkpoint=True, hours=STEPS*n, device_active_hours=active_hours,
                device_inactive_hours=STEPS*n-active_hours)


def verify_checkpoint(cohort, checkpoint, certificate):
    """Check a portable certificate and the native data it describes, including each resident's daily state."""
    facts = checkpoint_facts(cohort, checkpoint)
    design = checkpoint['data']['design']
    fingerprints = dict(replay_sha256=design['runtime']['proto_app_entry_replay_bundle_path'],
                        devices_sha256=design['runtime']['proto_app_entry_replay_device_path'],
                        profiles_sha256=design['profiles_sha256'], cohort_sha256=_digest(cohort))
    require(all(certificate.get(k) == v for k, v in facts.items()) and
            all(certificate[k] == v for k,v in fingerprints.items() if k in certificate) and
            certificate.get('frozen_source_and_input_hashes_match') is True and
            certificate.get('sqlite_prefix_exact_match') is True, 'D3 certificate differs from the checkpoint or cohort')
    return resident_ids(cohort)


def source_facts(source, folder, cfg, checkpoint):
    data = checkpoint['data']
    design = data['design']
    cohort = cfg['cohort']
    ids = resident_ids(cohort)
    manifest, = read(source / f'exp_group_manifest_{source.name}.json')
    require(manifest['status'] == 'ok' and manifest['group_id'] == data['parent_group'] == source.name and
            manifest['exp_id'] == data['parent_exp'] and manifest['agent_count'] == len(ids) and
            all(cfg['settings'].get(k) == v for k,v in design['settings'].items()) and
            manifest['stage_days'] == int(design['settings']['STAGE_DAYS']) and
            cfg['task_priors_sha256'] == design['runtime']['proto_task_occurrence_prior_path'] and
            int(cfg['settings']['PROTO_PAIRED_ENVIRONMENT_SEED']) == design['runtime']['proto_paired_environment_seed'],
            'Source run, pair seed, native experiment or cohort differs')
    require(cfg['settings'].get('PROTO_CAPTURE_DAY3') and cfg['settings'].get('PROTO_BRANCH_RECORD_REPLIES'),
            'Source did not record a native checkpoint and reply tape')
    inputs = source / 'inputs'
    replay_hash, device_hash, profile_hash = [_file_digest(inputs / name) for name in ('replay.csv','devices.csv','profiles.json')]
    hashes = {'replay.csv':replay_hash, 'devices.csv':device_hash, 'profiles.json':profile_hash}
    if 'input_sha256' in cfg:
        require(all(cfg['input_sha256'].get(k) == v for k,v in hashes.items()), 'Recorded source input fingerprints differ')
    require(design['source_sha256'] == cfg['source_sha256'] == _file_digest(source / 'experiment_source.zip') and
            profile_hash == cfg['profiles_sha256'] == design['profiles_sha256'] and
            replay_hash == design['runtime']['proto_app_entry_replay_bundle_path'] and
            cfg['original_reference_hash'] == cfg['reference_hash'] == replay_hash[:16] and
            device_hash == design['runtime']['proto_app_entry_replay_device_path'] and
            cfg['device_mapping_hash'] == device_hash[:16], 'Frozen source or input hashes differ')
    replay = get_replay_source(bundle_path=str(inputs/'replay.csv'), device_mapping_path=str(inputs/'devices.csv'), replay_days=DAYS)
    require(validate_bindings(replay, inputs/'profiles.json', len(ids)) == cohort,
            'Frozen profile, device or rank assignments differ from the source manifest')
    profiles = {p['id']:p for p in read(inputs/'profiles.json')}
    actors = {a['id']:a for a in data['actors']}
    sessions = daily_states(data['prefix'], ids)
    for binding in cohort:
        agent, device = binding['agent_id'], binding['device_id']
        profile = profiles[binding['profile_id']]
        status = actors[agent]['status']
        require(all(str(status[k]) == str(profile[k]) for k in
                    ('name','age','gender','education','occupation','background_story') if k in profile) and
                all(float(status[k]) == float(profile[k]) for k in ('digital_experience','vision_limit','past_fraud_experience')
                    if k in profile),
                'Checkpoint resident profile differs from the selected archived profile')
        persona = profile.get('persona')
        if 'profile_persona_status_field' in cfg and isinstance(persona, str) and persona.strip():
            require(cfg['profile_persona_status_field'] == 'personality' and
                    status.get('personality') == persona.strip(),
                    'Checkpoint personality differs from the selected profile persona')
        expected = {}
        for day in DAYS:
            for hour in range(24):
                bundle = replay.bundle_for_device(device_id=device, talkingdata_day=day, hour=hour)
                expected = update_habit_memory_from_bundle(expected, bundle)
            require(expected == sessions[agent, day]['proto_app_entry_habit_memory'],
                    f'Native replay differs from the frozen hours for resident {agent}, day {day}')
    tape_path = folder/'answers.jsonl'
    tape = BranchReplies(tape_path, replay=True, clock=None, original=None)
    receipt = read(source/'day4_model_replies.json')
    last_day = int(cfg['settings']['STAGE_DAYS'])
    require(receipt['mode'] == 'record' and receipt['records_sha256'] == _digest(sorted(_digest(r) for r in tape.saved.values())) and
            receipt['verified_model_exchanges'] == len(tape.saved) and all(
                r['agent_id'] in actors and (3 <= r['day'] < last_day or (r['day'], r['tick']) == (last_day, 1))
                for r in tape.saved.values()),
            'Reply tape differs from the source recording or contains a foreign actor/clock')
    prefix_only = cfg['settings'].get('PROTO_CLINIC_PREFIX_ONLY') == 'true'
    if prefix_only or not tape.saved:
        require(prefix_only and not tape.saved and manifest['stage_days'] == 3 and
                receipt.get('stopped_at_step') == STEPS and receipt.get('group') == source.name and
                receipt.get('checkpoint_sha256') == checkpoint['sha256'], 'Empty tape lacks its native D3 stop receipt')
    return dict(frozen_source_and_input_hashes_match=True, profiles_sha256=profile_hash, devices_sha256=device_hash,
                replay_sha256=replay_hash, cohort_sha256=_digest(cohort), historical_answers_sha256=_file_digest(tape_path),
                historical_record_count=len(tape.saved))


def verify_origin(source, cert_dir, expected_agents=None):
    cfg = read(source/'resolved_config.json')
    require(expected_agents is None or expected_agents == len(resident_ids(cfg['cohort'])), 'Requested population differs from the source cohort')
    checkpoint = read(cert_dir/'day3.json')
    certificate = read(cert_dir/CERTIFICATE)
    verify_checkpoint(cfg['cohort'], checkpoint, certificate)
    facts = source_facts(source, cert_dir, cfg, checkpoint)
    require(all(certificate[k] == v for k,v in facts.items() if k in certificate),
            'Authenticated input or reply-tape digest differs from the prefix certificate')
    return checkpoint, certificate, cfg


def certify(source, cert_dir, database):
    cfg = read(source/'resolved_config.json')
    checkpoint = read(cert_dir/'day3.json')
    facts = checkpoint_facts(cfg['cohort'], checkpoint)
    facts.update(source_facts(source, cert_dir, cfg, checkpoint))
    data = checkpoint['data']
    table = 'as_' + str(UUID(data['parent_exp'])).replace('-', '_') + '_mvp_status'
    with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        columns = [c[1] for c in db.execute(f'PRAGMA table_info({table})')]
        rows = db.execute(f'SELECT * FROM {table} WHERE day BETWEEN 1 AND 3 ORDER BY day,t,agent_id').fetchall()
    require(data['prefix'] == dict(columns=columns, rows=[list(r) for r in rows]), 'SQLite exports differ from the native checkpoint')
    facts.update(sqlite_prefix_exact_match=True, each_device_hour_compared=['active','exposure_total','category_counts','primary_category'])
    output = cert_dir/CERTIFICATE
    if output.exists():
        existing = read(output)
        verify_checkpoint(cfg['cohort'], checkpoint, existing)
        require(all(existing[k] == v for k,v in facts.items() if k in existing), 'Existing certificate differs')
        return existing
    _write_new(output, facts)
    return facts


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run', type=Path, required=True)
    parser.add_argument('--certificate-dir', type=Path, required=True)
    parser.add_argument('--database', type=Path, default=ROOT/'agentsociety_data/sqlite.db')
    args = parser.parse_args()
    result = certify(args.source_run.resolve(), args.certificate_dir.resolve(), args.database)
    print(f"Verified {result['residents']} residents, {result['reciprocal_family_links']} families and {result['hours']} replay person-hours.")
