import json
from itertools import product

import pytest

import score_clinic_formation_worlds as score
from proto.llm_trace import LLMRunInterrupted


def request(module, packet):
    return dict(module=module,phase='initial',kind='request',messages=[dict(role='user',content=json.dumps(packet))])


def test_manipulation_on_the_wire_and_neutral_stage():
    setting = score.ENV[score.ARMS[1]]
    item = request('task_appraisal',{'World / Stage Context':{**setting,'digital_stage':'steady'}})
    assert score.verified_environment([item],setting) == {'task_appraisal':1}
    with pytest.raises(LLMRunInterrupted,match='settings'):
        score.verified_environment([item],score.ENV[score.ARMS[0]])
    leaked = request('helper',{'env_context':{**setting,'digital_stage':'baseline_low_friction:steady'}})
    with pytest.raises(LLMRunInterrupted,match='label'):
        score.verified_environment([leaked],setting)


def test_memory_exposure_requires_a_matching_realized_settlement():
    past={'x':{'task_id':'y','outcome':'failure_after_attempt'}}
    packet={'related_episode_ids':['x'],'recent':[{'episode_id':'x','task_id':'y','outcome_type':'failure_after_attempt'}]}
    assert score.references({'prior':['x']},past)==[]
    assert score.references(packet,past)==['x']
    packet['recent'][0]['outcome_type']='success_self'
    with pytest.raises(LLMRunInterrupted,match='Recalled'):
        score.references(packet,past)


def test_no_help_or_technical_failure_can_still_have_a_previously_valid_disposition():
    assert score.primary_action('defer_goal','target','target',True,{},False)=='defer_goal'
    assert score.primary_action('drop_goal','overdue','target',True,{},False)=='other_task'
    assert score.primary_action('leave_pending',None,'target',True,{},False)=='leave_pending'
    assert score.primary_action(None,None,'target',True,{},False)=='missing_task_choice'
    assert score.primary_action('engage_goal','target','target',True,{'status':'technical_failure'},True)=='unresolved_after_help_request'


def test_subgroup_uses_started_same_family_setbacks_before_assignment():
    def resident(i, outcome):
        row=dict(day=1,task_family='service_application_submission',outcome_type=outcome)
        other=dict(day=1,task_family='unrelated',outcome_type='failure_after_attempt')
        return dict(id=i,status={'proto_stage_attempt_rows_json':json.dumps([row,other])})
    cp={'data':{'actors':[resident(i,'abandon_midway' if i==3 else 'avoid_without_attempt') for i in score.IDS]}}
    flags=score.preset_subgroup(cp)
    assert [i for i,v in flags.items() if v['prior_attempted_setback']]==[3]


def test_pairs_keep_missing_and_store_discordant_people():
    groups={a:{} for a in score.ARMS}
    for arm,i in product(score.ARMS,score.IDS):
        groups[arm][i]={'outcome':None if i==1 else arm==score.ARMS[2] and i==2}
    paired=score.paired_by_arm(groups,['outcome'])
    assert paired[score.ARMS[0]+'_to_'+score.ARMS[2]]['outcome']==dict(
        comparable=9,different=1,no_to_yes=[2],yes_to_no=[])


@pytest.mark.parametrize('size', [1, 10, 27, 30])
def test_formation_pairs_and_preassignment_setbacks_use_the_same_residents(size):
    people = tuple(range(12, 12 + size))
    setback = dict(day=2, task_family='service_application_submission', outcome_type='failure_after_attempt')
    residents = [dict(id=i, status={'proto_stage_attempt_rows_json': [setback] if i == people[-1] else []})
                 for i in people]
    helper = dict(id=1, status={'proto_stage_attempt_rows_json': [setback]})
    baseline = score.preset_subgroup({'data': {'actors': [helper, *residents]}}, people)
    assert tuple(baseline) == people
    assert [i for i, row in baseline.items() if row['prior_attempted_setback']] == [people[-1]]

    groups = {arm: {i: {'event': arm == score.ARMS[2] and i == people[-1]} for i in reversed(people)}
              for arm in score.ARMS}
    result = score.paired_by_arm(groups, ['event'], people)
    assert result[score.ARMS[0] + '_to_' + score.ARMS[2]]['event'] == dict(
        comparable=size, different=1, no_to_yes=[people[-1]], yes_to_no=[])
    changed_arm = groups[score.ARMS[-1]]
    changed_arm[1] = changed_arm.pop(people[-1])
    with pytest.raises(LLMRunInterrupted, match='Incomplete paired'):
        score.paired_by_arm(groups, ['event'], people)


def test_fallback_probability_is_excluded_from_raw_llm_scores():
    rule={'attempt_self':0.1,'seek_help_then_attempt':0.1,'avoid':0.8}
    raw={'attempt_self_score':0.4,'seek_help_score':0.3,'avoid_score':0.3}
    row=dict(native_rule_weights=rule,raw_strategy_scores=raw,samples={'strategy':{'final_weights':rule}})
    stats=score.strategy_profile([row,{**row,'raw_strategy_scores':{}}])
    assert stats['raw_llm_scores']==dict(decisions=1,mean=raw)
    assert stats['sampled_policy_probabilities']==dict(decisions=2,mean=rule)


def test_read_appraisal_and_strategy_by_task_before_opportunity_context_is_attached():
    rows=[dict(module='strategy',task_id=task,kind=kind,call_id=task,parsed={'avoid_score':value,'reason':'omit'})
          for task,value in (('assigned',0.2),('other',0.9)) for kind in ('request','parse')]
    assert score.model_judgment(rows,'assigned','strategy')=={'avoid_score':0.2}
    with pytest.raises(LLMRunInterrupted,match='without its target-task'):
        score.model_judgment(rows[1:],'assigned','strategy')


def test_accepted_defer_survives_unrelated_phone_activity_failure(monkeypatch):
    monkeypatch.setattr(score,'check_plan_calls',lambda rows,route: {'available_opportunities':[{'opportunity_id':oid}]})
    task='today_clinic'
    oid=score.opportunity_id_for_task(task)
    fixture=dict(agent_id=1,day=5,hour=9,task_id=task,opportunity_id=oid)
    ledger={'opportunities':{oid:{'template':{'task_id':task},'status':'deferred'}}}
    route=dict(agent_id=1,talkingdata_day=5,hour=9,module='hourly_intention',kind='hourly_intention',
               technical_failure=True,accepted_choice=dict(kind='defer_goal',opportunity_id=oid,next_review_at_sim_hour=108))
    records=[request('app_plan',dict(inputs={'available_opportunities':[{'opportunity_id':oid}]},
                                     targets={'o1':oid},actions=['engage_goal@o1'])),route]
    measured=score.inspect_hour(records,ledger,fixture,9,{},101)
    assert measured['invalid_hourly_record'] and measured['scheduled_defer'] and measured['scheduled_hour']==108
    assert measured['unresolved_focal_decision'] is False and measured['operation_started'] is False
    raw=dict(route,hour=10,accepted_choice=None)
    unresolved=score.inspect_hour([raw],ledger,fixture,10,{},101)
    assert unresolved['unresolved_focal_decision'] and unresolved['operation_started'] is None
    summary=score.cumulative([measured,unresolved])
    assert summary['scheduled_defer_count']==1 and summary['unknown_hours_while_unresolved']==1
    assert summary['independent_start_count']==summary['explicit_drop_count']==0
    assert summary['ascertainable_events']['scheduled_defer'] is True
    assert summary['ascertainable_events']['independent_start'] is None
