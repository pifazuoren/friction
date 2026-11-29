"""Audit matched Day 3 worlds, actual Day 4 experience and next-day booking dispositions."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from itertools import combinations
import json
from pathlib import Path

from check_hourly_intention_run import check_plan_calls
from check_social_memory_run import request_packet
from proto.hourly_intention import opportunity_id_for_task
from proto.paired_random import PairedRandomProvider
from proto.world_checkpoint import _digest
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import fingerprint, require
from score_clinic_delay_week import (ADMISSIONS, IDS, ProviderAccounting, STAGES, certified_residents, checked_files,
                                     index_residents, menu_has_booking, people_rows, read, single)
from score_login_information_value import pair_disagreement, sum_observed

ARMS = ('baseline_low_friction', 'high_friction_low_assist', 'low_friction_high_assist')
ENV_FIELDS = ('friction_level','malicious_friction_level','complexity_level','risk_level','assist_level',
              'accessibility_level','human_support_level')
ENV = {k:dict(zip(ENV_FIELDS,values,strict=True)) for k, values in zip(ARMS, (
    (1,1,1,1,1,1,1), (3,3,3,3,0,0,0), (0,0,0,1,3,3,3)),strict=True)}
ACTIONS = ('entered','operation_started','independent_start','help_sent','help_delivered','assisted_start',
           'scheduled_defer','left_pending','explicit_drop','lower_avoid','midway_exit','success')


def verified_environment(events, expected):
    """Inspect the actual fields sent to each reached stage, including later ordinary tasks."""
    counts = Counter()
    for e in events:
        if e['kind']!='request' or e['phase']!='initial' or e['module'] not in ('app_needs','app_plan','task_appraisal','helper'):
            continue
        packet = request_packet(e)
        module = e['module']
        if module in ('app_needs','app_plan'):
            env = packet['inputs']['environment_cues']
        elif module=='helper':
            env = packet['env_context']
        else:
            env = packet['World / Stage Context']
        for label in ('stage_key', 'digital_stage'):
            if label in env:
                require(env[label] == 'steady','Administrative treatment label disclosed in wire context')
        fields = [k for k in ENV_FIELDS if k in env]
        require(fields and all(env[k] == expected[k] for k in fields), f'{module} received different environmental settings')
        required = set(ENV_FIELDS) if module != 'helper' else set(ENV_FIELDS)-{'malicious_friction_level'}
        require(required.issubset(fields),'Incomplete numeric treatment exposure')
        counts[module] += 1
    return counts


def references(packet, episodes):
    """Find facts from actual, previously settled Day 4 episodes in parsed *user* messages."""
    found=set()
    def visit(x):
        if isinstance(x, dict):
            ep = episodes.get(x.get('episode_id'))
            if ep is not None and 'outcome_type' in x:
                require(x.get('task_id') == ep['task_id'] and x['outcome_type'] == ep['outcome'],
                        'Recalled booking disagrees with original settlement')
                for k in ('strategy_type','requested_strategy_type','support_style','support_delivery_status'):
                    if k in x and ep.get(k) is not None:
                        require(x[k]==ep[k],'Recalled booking strategy or support differs from settlement')
                found.add(x['episode_id'])
            for v in x.values():
                visit(v)
        elif isinstance(x,list):
            for v in x:
                visit(v)
    visit(packet)
    return sorted(found)


def primary_action(choice, chosen, target, actionable, decision, help_sent):
    if not choice:
        return 'missing_task_choice'
    if choice in ADMISSIONS and chosen == target:
        if not decision or decision.get('status') != 'completed':
            return 'unresolved_after_help_request' if help_sent else 'unresolved_after_entry'
        if decision['action']=='avoid':
            return 'avoid_before_start'
        return 'help_then_start' if decision.get('help_used') else 'independent_start'
    if chosen and chosen != target:
        return 'other_task'
    if chosen==target and choice in ('defer_goal','drop_goal','recall_goal'):
        return choice
    if choice=='leave_pending' and actionable:
        return 'leave_pending'
    if not actionable:
        return 'target_not_actionable'
    return choice


def model_judgment(events, task, module):
    # Appraisal and strategy are logged before an opportunity ID is attached to trace context.
    relevant=[e for e in events if e['module']==module and e.get('task_id')==task]
    requests={e['call_id'] for e in relevant if e['kind']=='request'}
    answers=[e for e in relevant if e['kind']=='parse' and e.get('parsed')]
    require(all(e['call_id'] in requests for e in answers),'Model judgment without its target-task request')
    parsed=answers[-1]['parsed'] if answers else {}
    return {k:v for k,v in parsed.items() if type(v) in (int,float)}


def inspect_hour(events, ledger, fixture, hour, old_episodes, seed):
    task, oid = fixture['task_id'],fixture['opportunity_id']
    resident, day = fixture['agent_id'],fixture['day']
    route=single(events,'hourly_intention','hourly_intention')
    require(route and (route['talkingdata_day'],route['hour'],route['agent_id'])==(day,hour,resident),
            'Missing or swapped resident route')
    observation = check_plan_calls(events,route)
    require(oid==opportunity_id_for_task(task) and ledger['opportunities'][oid]['template']['task_id']==task,
            'Native ledger lost the assigned opportunity')
    offer=ledger['opportunities'][oid]
    plans=[e for e in events if (e['module'],e['kind'],e.get('phase'))==('app_plan','request','initial')]
    packet=request_packet(plans[0]) if plans else None
    actionable=menu_has_booking(packet,oid)
    visible=(any(o['opportunity_id']==oid for o in observation['available_opportunities']) if observation is not None else None)
    require(not actionable or visible,'Actionable booking absent from observation')
    if visible and 'offer' in fixture:
        shown=next(o for o in observation['available_opportunities'] if o['opportunity_id']==oid)
        for field in ('source','offered_at_sim_hour','required_channel','visible_description','known_deadline_sim_hour'):
            require(shown[field]==fixture['offer'][field],'Current-world service presented a different task or deadline')
    chosen=route.get('accepted_choice') or {}
    kind=chosen.get('kind')
    chosen_oid=chosen.get('opportunity_id')
    if not chosen_oid and chosen.get('goal_id'):
        states=(route.get('goal_state_before'), route.get('goal_state_after'))
        chosen_oid=next((v['opportunity_id'] for v in states if v and v.get('goal_id')==chosen['goal_id']),None)
    focal=[e for e in events if e.get('task_id')==task and e.get('opportunity_id')==oid]
    decision=single(focal,'task','decision')
    settled=single(focal,'hourly_intention','goal_outcome')
    entered=kind in ADMISSIONS and route.get('task_id')==task
    if entered:
        require(visible and route['task_started'] and chosen_oid in (oid,None) and route.get('opportunity_id')==oid,
                'Booking entered without a matching routing record')
        chosen_oid=oid
    if decision or settled:
        require(entered,'Focal booking executed without accepted booking route')
    final=settled.get('status')=='completed'
    if final:
        require(decision.get('status')=='completed' and decision['episode_id']==settled['episode_id'] and
                decision['action']==settled['strategy_type'] and decision['outcome']==settled['outcome_type'],
                'No matching settled task episode')
    require(not entered or final or settled.get('status')=='technical_failure' or decision.get('status')=='technical_failure',
            'Accepted task has no outcome or technical disposition')
    known=bool(kind and (not entered or final))
    helper_requests=[e for e in focal if (e['module'],e['kind'],e.get('phase'))==('helper','request','initial')]
    require(len(helper_requests)<=1 and all(request_packet(e)['task']['task_id']==task for e in helper_requests),
            'Mismatched helper request')
    sent=bool(helper_requests)
    delivered=decision.get('support_delivery_status')=='delivered'
    if delivered:
        parses=[e.get('parsed') for e in focal if e['module']=='helper' and e['kind']=='parse' and e.get('parsed')]
        require(sent and decision['support_request_id'] and parses and parses[-1]['responded'],'No verified reply for delivered help')
    actual=settled.get('operation_started') if final else False if known else None
    outcome=decision.get('outcome')
    success=outcome in ('success_self','success_with_help')
    require(not success or (actual and offer['status']=='completed'),'Simulated booking success missing from ledger')
    draws={}
    for e in focal:
        if e['kind']=='sample' and e['module'] in ('strategy','outcome'):
            mod=e['module']
            require(e['environment_pair_seed']==seed and mod not in draws and
                    e['draw']==PairedRandomProvider(seed).rng(resident,oid,e['decision_index'],mod).random(),
                    'Mismatched native paired draw')
            draws[mod]=dict(draw=e['draw'],action=e['action'],decision_index=e['decision_index'])
            if mod=='strategy':
                draws[mod]['final_weights']=e['final_weights']
    memory, message_hashes={},{}
    needs_saw_description=None
    for e in events:
        mod=e['module']
        if e['kind']!='request' or e.get('phase')!='initial' or mod not in STAGES:
            continue
        if mod in ('task_appraisal','strategy') and e.get('task_id')!=task:
            continue
        body=request_packet(e)
        memory[mod]=references(body,old_episodes)
        message_hashes[mod]=fingerprint(e['messages'])
        if mod=='app_needs':
            needs_saw_description=any(f.get('visible_description')==fixture['task_template']['visible_description']
                                      for f in body['inputs'].get('actionable_task_facts',[]))
        if mod=='task_appraisal':
            actual_task=body['Current Task']
            require(actual_task['task_id']==task and actual_task['difficulty']==fixture['task_template']['difficulty'],
                    'Appraisal used incorrect task identity or difficulty')
    parsed={mod:model_judgment(events,task,mod) for mod in ('task_appraisal','strategy')}
    if decision.get('strategy_source')=='hybrid_blended':
        from proto.llm_psychology import _normalize_strategy_score_weights
        scores=parsed['strategy']
        require(decision['llm_weights']==_normalize_strategy_score_weights(
            scores['attempt_self_score'],scores['seek_help_score'],scores['avoid_score']),
            'Raw model scores disagree with weights used in the settled decision')
    mode=primary_action(kind,chosen_oid,oid,actionable,decision,sent)
    # A validated task disposition remains observable if the follow-on ordinary App reply failed.
    retry=decision.get('retry_review') or {}
    own=chosen_oid==oid
    if own and kind in ('defer_goal','drop_goal'):
        expected_status={'defer_goal':'deferred','drop_goal':'dropped'}[kind]
        require(offer['status']==expected_status,'Validated target disposition disagrees with ledger')
    if own and kind=='defer_goal':
        require(type(chosen.get('next_review_at_sim_hour')) is int and chosen['next_review_at_sim_hour']>(day-1)*24+hour,
                'Scheduled defer without a future appointment')
    return dict(agent_id=resident,day=day,hour=hour,task_id=task,opportunity_id=oid,
                action=mode,task_choice=kind,chosen_opportunity_id=chosen_oid,actionable=actionable,visible=visible,
                needs_saw_description=needs_saw_description,
                entered=entered if kind else None,operation_started=actual,
                independent_start=(actual and decision.get('action')=='attempt_self') if known else None,
                help_sent=sent if known or sent else None,help_delivered=delivered if known or delivered else None,
                assisted_start=(actual and delivered and decision.get('help_used') is True) if known else None,
                scheduled_defer=(own and kind=='defer_goal') if kind else None,
                scheduled_hour=chosen.get('next_review_at_sim_hour') if own and kind=='defer_goal' else None,
                left_pending=(kind=='leave_pending' and (actionable is True or
                    offer.get('left_pending_at_sim_hour')==(day-1)*24+hour)) if kind else None,
                explicit_drop=(own and kind=='drop_goal') if kind else None,
                lower_avoid=(outcome=='avoid_without_attempt') if known else None,
                midway_exit=(outcome=='abandon_midway') if known else None,success=success if known else None,
                episode_id=decision.get('episode_id'), outcome=outcome, target_status=offer['status'],
                requested_support_style=decision.get('requested_support_style'),
                actual_support_style=decision.get('support_style'),delivery_status=decision.get('support_delivery_status'),
                executed_strategy=decision.get('action'),
                requested_strategy=decision.get('requested_strategy_type',decision.get('requested_action')),
                strategy_source=decision.get('strategy_source'),strategy_status=decision.get('strategy_status'),
                raw_strategy_scores=parsed['strategy'],appraisal=parsed['task_appraisal'],
                native_rule_weights=decision.get('rule_weights'),samples=draws,success_probability=decision.get('success_probability'),
                post_decision_review=retry.get('status'),post_decision_review_at=retry.get('next_review_at_sim_hour'),
                old_settled_facts_in_initial_prompts=memory,initial_messages_sha256=message_hashes,
                accepted_task_choice=bool(kind),
                invalid_hourly_record=bool(route['technical_failure']), unresolved_focal_decision=not known)


def cumulative(rows):
    """Observed events (counts) plus missing windows. Terminal success supersedes later unrelated hours."""
    result=dict(scheduled_window_hours=len(rows),initial_action=rows[0]['action'],end_of_day_ledger_status=rows[-1]['target_status'])
    reached=[r for r in rows if r['entered']]
    unknown=[r for r in rows if r['unresolved_focal_decision'] and r['target_status'] not in
             {'completed','dropped','expired','resolved_offline'}]
    ascertainable={}
    for field in ACTIONS:
        result[field]=any(r[field] is True for r in rows)
        result[field+'_count']=sum(r[field] is True for r in rows)
        ascertainable[field]=None if not result[field] and any(r[field] is None for r in unknown) else result[field]
    result.update(observed_task_decisions=len(reached),native_settled_episodes=sum(r['episode_id'] is not None for r in rows),
        unknown_hours_while_unresolved=len(unknown),ascertainable_events=ascertainable,
        first_started_hour=next((r['hour'] for r in rows if r['operation_started']),None),
        reminders_scheduled_after_decision=sum(r['post_decision_review_at'] is not None for r in reached),
        explicit_no_reminder_after_decision=sum(r['post_decision_review']=='no_reminder' for r in reached),
        outcomes=dict(Counter(r['outcome'] for r in reached if r['outcome'])),
        episode_ids=[r['episode_id'] for r in reached if r['episode_id']])
    return result


def paired_by_arm(by_arm, fields, persons=IDS):
    require(set(by_arm) == set(ARMS) and all(set(by_arm[arm]) == set(persons) for arm in ARMS),
            'Incomplete paired formation worlds')
    results={}
    for a,b in combinations(ARMS,2):
        result={}
        for field in fields:
            data=[(by_arm[a][i][field],by_arm[b][i][field]) for i in persons]
            result[field]={**pair_disagreement(data),
                'no_to_yes':[i for i,(x,y) in zip(persons,data,strict=True) if x is False and y is True],
                'yes_to_no':[i for i,(x,y) in zip(persons,data,strict=True) if x is True and y is False]}
        results[a+'_to_'+b]=result
    return results


def strategy_profile(rows):
    """Compare model judgments and executed probabilities over the calls where each exists."""
    raw_keys=('attempt_self_score','seek_help_score','avoid_score')
    policy_keys=('attempt_self','seek_help_then_attempt','avoid')
    inputs={'raw_llm_scores':(raw_keys,[r['raw_strategy_scores'] for r in rows]),
            'rule_probabilities':(policy_keys,[r['native_rule_weights'] for r in rows]),
            'sampled_policy_probabilities':(policy_keys,[r['samples'].get('strategy',{}).get('final_weights') for r in rows])}
    result={}
    for name,(keys,items) in inputs.items():
        observed=[item for item in items if item and all(k in item for k in keys)]
        result[name]=dict(decisions=len(observed),mean={k:sum(item[k] for item in observed)/len(observed)
                                                       for k in keys} if observed else {})
    return result


def summarize(groups, *, first, persons=IDS):
    out={}
    paired_groups=groups if first else {arm:{i:r['ascertainable_events'] for i,r in people.items()}
                                         for arm,people in groups.items()}
    for arm in ARMS:
        rows=list(groups[arm].values())
        stat={f:sum_observed(r[f] for r in rows) for f in ACTIONS}
        if first:
            out[arm]=dict(scheduled=len(rows), endpoints=stat,choices=dict(Counter(r['action'] for r in rows)),
                          missing=sum(r['unresolved_focal_decision'] for r in rows),
                          task_visible=sum_observed(r['visible'] for r in rows),
                          admission_on_menu=sum_observed(r['actionable'] for r in rows),
                          needs_saw_purpose=sum_observed(r['needs_saw_description'] for r in rows),
                          strategy_sources=dict(Counter(r['strategy_source'] for r in rows if r['strategy_source'])),
                          strategy_profile=strategy_profile(rows),
                          mean_success_probability_among_starts=(sum(r['success_probability'] for r in rows if r['operation_started'])
                              / stat['operation_started']['yes']) if stat['operation_started']['yes'] else None,
                          requested_and_delivered_styles=dict(Counter(
                              f"{r['requested_support_style']}/{r['actual_support_style']}" for r in rows if r['help_sent'])),
                          valid_task_with_invalid_hourly_record=sum(r['accepted_task_choice'] and r['invalid_hourly_record'] for r in rows),
                          initial_memory_exposure={stage:dict(
                              requests=sum(stage in r['old_settled_facts_in_initial_prompts'] for r in rows),
                              requests_containing_verified_day4_facts=sum(bool(r['old_settled_facts_in_initial_prompts'].get(stage)) for r in rows))
                            for stage in STAGES})
        else:
            out[arm]=dict(scheduled=len(rows),residents_with_observed_event=stat,
                          ascertainable_endpoints={f:sum_observed(r['ascertainable_events'][f] for r in rows) for f in ACTIONS},
                          residents_with_any_unknown_unresolved_hour=sum(r['unknown_hours_while_unresolved']>0 for r in rows),
                          total_recorded_starts=sum(r['operation_started_count'] for r in rows),
                          residents_scheduling_post_decision_review=sum(r['reminders_scheduled_after_decision']>0 for r in rows),
                          residents_declining_post_decision_reminder=sum(r['explicit_no_reminder_after_decision']>0 for r in rows),
                          terminal_statuses=dict(Counter(r['end_of_day_ledger_status'] for r in rows)),
                          outcomes=dict(sum((Counter(r['outcomes']) for r in rows),Counter())))
    return dict(by_arm=out,paired=paired_by_arm(paired_groups,ACTIONS,persons))


def preset_subgroup(checkpoint, persons=IDS):
    prepared={}
    selected=[r for r in checkpoint['data']['actors'] if r['id'] in persons]
    residents=index_residents(selected,persons,'Incomplete baseline eligibility assessment',key='id')
    for resident in residents.values():
        native=resident['status'].get('proto_stage_attempt_rows_json') or []
        attempts=json.loads(native) if isinstance(native,str) else native
        require(all(row['day'] in (0,1,2) for row in attempts),'Preassignment histories include a later event')
        observed=Counter(row['outcome_type'] for row in attempts if row['task_family']=='service_application_submission'
                         and row['outcome_type'] in ('failure_after_attempt','failure_even_with_help','abandon_midway'))
        prepared[resident['id']]=dict(prior_attempted_setback=bool(observed),outcomes=dict(observed))
    return prepared


def check_fixture(f, person, day, expected):
    from clinic_formation_intervention import DESCRIPTIONS, FAMILY
    name=f'clinic_formation_d{day}_p{person:02d}'
    oid=opportunity_id_for_task(name)
    template,offer=f['task_template'],f['offer']
    require((f['agent_id'],f['day'],f['hour'],f['task_id'],f['opportunity_id'])==(person,day,9,name,oid)
            and template['task_id']==name and template['task_family']==FAMILY and template['visible_description']==DESCRIPTIONS[day]
            and offer['opportunity_id']==oid and offer['offered_at_sim_hour']==(day-1)*24+9
            and offer['known_deadline_sim_hour']==(day-1)*24+23 and offer['source']=='clinic_booking'
            and oid in f['visible_opportunity_ids'] and f['environment']==expected,
            'Focal booking, time, environment or task purpose changed')


def audit(out, cert_dir, *, expected_agents=None):
    from run_clinic_delay_week import load_resume
    out, cert_dir=Path(out),Path(cert_dir)
    design,complete=read(out/'design.json'),read(out/'run-complete.json')
    checkpoint=read(cert_dir/'day3.json')
    cert=read(cert_dir/'day3-prefix-check.json')
    persons=certified_residents(design,checkpoint,cert,expected_agents)
    actor_ids={r['id'] for r in checkpoint['data']['actors']}
    helpers=actor_ids.difference(persons)
    initial=_digest({k:checkpoint['data'][k] for k in ('actors','engine','worker','experiment_rng')})
    require(design['arms']==list(ARMS) and design['source_sha256']==digest(out/'experiment_source.zip') and
            complete['design_sha256']==digest(out/'design.json') and
            design['day3_sha256']==checkpoint['sha256'] and
            design['focal_flags']=={'PROTO_TASK_PHONE_POLICY':'combined','PROTO_PENDING_REVIEW_POLICY':'every_hour'} and
            design['flags']['PROTO_NEEDS_SEES_ACTIONABLE_TASKS']=='true' and
            design['historical_answers_sha256']==digest(cert_dir/'answers.jsonl'),'Study source, provenance or paired cohort differs')
    seed=design['seed']
    subgroup=preset_subgroup(checkpoint,persons)
    meter=ProviderAccounting(out,cert_dir/'answers.jsonl',actor_ids,cert.get('historical_record_count'))
    rows, first, last=[],{},{}
    env_stats, coverage, same_day5, levels_by_arm={}, {},{},{}
    snapshots,terminal_hashes={},{}
    exposures={}
    origins_by_arm={}
    regular_exposure=defaultdict(Counter)
    for arm in ARMS:
        before=initial
        origins_before=meter.origins.copy()
        status=defaultdict(Counter)
        prior={i:{} for i in persons}
        for day in (4,5):
            expected=ENV[arm if day==4 else ARMS[0]]
            fixtures={}
            stream=defaultdict(list)
            wire_env=Counter()
            for hour in range(24):
                path=out/arm/'main'/f'D{day}-{hour:02}'
                done,targets=checked_files(path,arm,day,hour,'main',before,persons)
                require(all(digest(path/name)==value for name,value in done['artifacts'].items()) and
                        {'target.json','exchanges.jsonl'}<=set(done['artifacts']),'Changed logical evidence or provider tape')
                before=done['after_sha256']
                if hour==0:
                    switch=read(path/'environment.json')
                    require(done['environment_sha256']==digest(path/'environment.json') and
                            switch['arm']==arm and switch['day']==day and switch['environment']==expected,
                            'World environment receipt failed')
                    levels_by_arm.setdefault(arm,{})[day]=switch['environment']
                if hour==9:
                    fixtures=index_residents(read(path/'fixture.json'),persons,'Missing assigned booking')
                    require(done['fixture_sha256']==digest(path/'fixture.json'),'Changed booking fixture hash')
                    for i,f in fixtures.items():
                        check_fixture(f,i,day,expected)
                        task=f['task_template']
                        fidelity=dict(difficulty=task['difficulty'],friction_tier=f['friction_tier'],
                                      ambient_support_tier=f['ambient_support_tier'],visible_description=task['visible_description'])
                        require(exposures.setdefault((arm,day),fidelity)==fidelity,
                                'Resident booking features differ within the same arm and day')
                        if day==5:
                            comparable={k:f[k] for k in ('task_template','offer','environment','friction_tier','ambient_support_tier')}
                            require(same_day5.setdefault(i,comparable)==comparable,'Unequal Day 5 focal task or environment')
                events=people_rows(path,day,hour,persons,helpers,source_hash=design['source_sha256'])
                require(all(not any(arm_id in message['content'] for arm_id in ARMS)
                            for stream_rows in events.values() for e in stream_rows if e['kind']=='request'
                            for message in e['messages']), 'A model received an administrative world name')
                meter.verify_lane(path,arm,day,hour,'main',events)
                for i,r in events.items():
                    wire_env.update(verified_environment(r,expected))
                    route=single(r,'hourly_intention','hourly_intention')
                    require(route and (route['agent_id'],route['talkingdata_day'],route['hour'])==(i,day,hour),
                            'Incorrect continuity')
                    status[i][route['status']]+=1
                    if day==5 and hour<9:
                        for st in STAGES:
                            initials=[e for e in r if (e['module'],e['kind'],e.get('phase'))==(st,'request','initial')]
                            if any(references(request_packet(e),prior[i]) for e in initials):
                                regular_exposure[arm][f'person_hours_with_{st}_prior_focal_facts']+=1
                    if hour<9:
                        check_plan_calls(r,route)
                        continue
                    current=inspect_hour(r,targets[i]['goal_state'],fixtures[i],hour,prior[i] if day==5 else {},seed)
                    if current['episode_id'] and day==4:
                        eid=current['episode_id']
                        require(eid not in prior[i],'Repeated Day 4 episode ID')
                        prior[i][eid]=dict(task_id=current['task_id'],outcome=current['outcome'],
                            strategy_type=current['executed_strategy'],requested_strategy_type=current['requested_strategy'],
                            support_style=current['actual_support_style'],support_delivery_status=current['delivery_status'])
                    stream[i].append(current)
                if hour==0 or (day,hour)==(5,23):
                    label='after' if hour==23 else 'before'
                    file=path/f'psychology-{label}.json'
                    require(done['artifacts'][file.name]==digest(file),'Changed psychological snapshot')
                    snapshots[arm,day,hour]=index_residents(read(file),persons,'Missing state snapshot')
            require(all(len(stream[i])==15 for i in persons),'Incomplete release-to-midnight follow-up')
            first[arm,day]={i:stream[i][0] for i in persons}
            last[arm,day]={i:cumulative(stream[i]) for i in persons}
            for i in persons:
                rows.append(dict(arm=arm,day=day,agent_id=i,initial=stream[i][0],through_23=last[arm,day][i],
                                 subsequent_observations=[r for r in stream[i][1:] if
                                     r['entered'] or r['scheduled_defer'] or r['left_pending'] or r['explicit_drop'] or
                                     (r['unresolved_focal_decision'] and r['target_status'] not in ('completed','dropped','expired'))]))
            env_stats[arm,day]=dict(wire_env)
        coverage[arm]={f'P{i:02d}':dict(status[i]) for i in persons}
        require(all(sum(counts.values())==48 for counts in coverage[arm].values()),'Incomplete resident-hour plan records')
        origins_by_arm[arm]=dict(meter.origins-origins_before)
        checkpoint_end=load_resume(out/arm/'resume.json.gz')
        require(checkpoint_end['sha256']==before and checkpoint_end['receipt']==read(out/arm/'main/D5-23/complete.json'),
                'End-of-day-five world checkpoint differs from the hourly receipts')
        terminal_hashes[arm]=before
    paid=meter.result()
    paid['logical_origins_by_arm']=origins_by_arm
    require(paid['actual_http_attempts']==complete['transport']['http_attempts'] and
            paid['verified_new_answers']==complete['transport']['http_answered'] and
            paid['physical_tokens']['total_tokens']==complete['transport']['total_tokens'],
            'Provider completion totals disagree')
    per_arm_hours=len(design['steps'])*len(persons)
    require(design['steps']==list(range(72,120)) and design['offer_steps']==[81,105] and
            complete['source_sha256']==design['source_sha256'] and complete['day3_world_sha256']==design['day3_world_sha256']==initial and
            complete['day3_sha256']==checkpoint['sha256'] and complete['arms']==list(ARMS) and complete['branch_steps']==48 and
            complete['postprefix_person_hours']==len(ARMS)*per_arm_hours and
            len(rows)==len(ARMS)*len(design['offer_steps'])*len(persons) and paid['actual_http_attempts']<=design['max_http'],
            'Uncertified observation window or completion total')
    reference=snapshots[ARMS[0],4,0]
    require(all(snapshots[arm,4,0]==reference for arm in ARMS),'Preassignment psychology or task memories differ')
    state={}
    numeric=('helplessness_score','avoidance_tendency','trust_in_apps','task_self_efficacy')
    for arm in ARMS:
        state[arm]={}
        for day,hour in ((4,0),(5,0),(5,23)):
            vals=snapshots[arm,day,hour]
            state[arm][f'D{day}-{hour:02}'+('-after' if hour==23 else '-before')]=dict(
                mean={field:sum(float(r[field]) for r in vals.values())/len(vals) for field in numeric},
                per_person={p:{field:float(r[field]) for field in numeric} for p,r in vals.items()})
    for day in (4,5):
        for resident in persons:
            for mechanism in ('strategy','outcome'):
                paired_draws={r['samples'][mechanism]['draw'] for arm in ARMS
                              if mechanism in (r:=first[arm,day][resident])['samples']}
                require(len(paired_draws)<=1,'First-hour environment draws differ for the same resident/task')
    summary={}
    subgroup_ids=[i for i in persons if subgroup[i]['prior_attempted_setback']]
    for day in (4,5):
        first_day={a:first[a,day] for a in ARMS}
        last_day={a:last[a,day] for a in ARMS}
        summary[day]=dict(first_hour=summarize(first_day,first=True,persons=persons),
                          through_23=summarize(last_day,first=False,persons=persons))
    return dict(residents=len(persons),postprefix_hours_by_arm=per_arm_hours,scheduled_first_opportunities=len(rows),
                day3_checkpoint_sha256=checkpoint['sha256'],initial_world_sha256=initial,source_sha256=design['source_sha256'],
                day5_final_world_sha256=terminal_hashes,
                design_sha256=digest(out/'design.json'),scorer_sha256=digest(Path(__file__)),seed=seed,
                environment_by_arm_day=levels_by_arm,validated_wire_environment_stages={a:{d:env_stats[a,d] for d in (4,5)} for a in ARMS},
                common_day5_focal_task_hash_by_person={i:fingerprint(v) for i,v in same_day5.items()},
                main_plan_status=coverage,main_plan_status_by_arm={arm:dict(sum(
                    (Counter(v) for v in coverage[arm].values()),Counter())) for arm in ARMS},
                pre_day5_09_memory_exposure=dict(regular_exposure),
                task_fidelity={a:{d:exposures[a,d] for d in (4,5)} for a in ARMS}, psychological_state_snapshots=state,
                preassignment_same_family_setbacks=subgroup,subgroup_people=subgroup_ids,
                subgroup_day5_observed={arm:{field:sum_observed(first[arm,5][i][field] for i in subgroup_ids)
                    for field in ACTIONS} for arm in ARMS},
                subgroup_day5_through_23={arm:{field:sum_observed(last[arm,5][i]['ascertainable_events'][field] for i in subgroup_ids)
                    for field in ACTIONS} for arm in ARMS},provider=paid,by_day=summary,person_day_results=rows)


if __name__=='__main__':
    cli=ArgumentParser(description=__doc__)
    for arg in ('run','certificate_dir','output'):
        cli.add_argument(arg,type=Path)
    cli.add_argument('--agents',type=int,help='Require this many residents in the certified cohort')
    args=cli.parse_args()
    write_json(args.output,audit(args.run,args.certificate_dir,expected_agents=args.agents))
