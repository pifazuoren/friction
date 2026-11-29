import json

import pytest

from proto.llm_trace import LLMRunInterrupted
from run_clinic_delay_week import FORK, HOURS, PROBES, clock, http_budget, load_resume, save_resume, slot_dir, verify_file


@pytest.mark.parametrize('people', [1,10,27,30])
def test_each_resident_has_a_complete_week_with_two_independent_probes(tmp_path, people):
    hours = people * (FORK-HOURS[0] + HOURS[-1]+1-FORK)
    assert hours + people * 72 == people * 7 * 24
    assert clock(FORK) == (4,9)
    assert sorted((step-FORK, clock(step)) for step in PROBES) == [(24,(5,9)),(72,(7,9))]
    assert slot_dir(tmp_path,'self_failure','probe',105) != slot_dir(tmp_path,'self_failure','main',105)
    assert slot_dir(tmp_path,'self_success','main',105) != slot_dir(tmp_path,'self_failure','main',105)


def test_provider_budget_scales_with_bound_population_and_can_be_reduced(tmp_path):
    assert http_budget(1, None, 8500) == 850
    assert http_budget(30, None, 8500) == 25500
    assert http_budget(27, 1000, 8500) == 1000
    assert http_budget(27, 22950, 8500) == 22950
    sealed = tmp_path/'design.json'
    sealed.write_text(json.dumps(dict(max_http=4000)))
    assert http_budget(27, None, 8500, sealed) == 4000
    with pytest.raises(LLMRunInterrupted, match='22950'):
        http_budget(27, 22951, 8500)


def test_resume_preserves_unicode_and_restores_last_hour_after_restart(tmp_path):
    path=tmp_path/'last.json.gz'
    before=dict(experiences=['自己提交成功'])
    after=dict(experiences=['自己提交成功','后来预约'])
    save_resume(path,before,dict(step=104))
    save_resume(path,after,dict(step=105))
    record=load_resume(path)
    assert record['data']==after
    assert record['receipt']=={'step':105}


def test_resume_checks_digest_and_refuses_conflicting_evidence(tmp_path):
    import gzip
    path=tmp_path/'last.json.gz'
    with gzip.open(path,'wt') as handle:
        json.dump(dict(data={'clock':1},sha256='invalid'),handle)
    with pytest.raises(LLMRunInterrupted):
        load_resume(path)
    sealed=tmp_path/'complete.json'
    verify_file(sealed,{'before_sha256':'a'})
    with pytest.raises(LLMRunInterrupted):
        verify_file(sealed,{'before_sha256':'b'})
