import json

import pytest

from proto.llm_trace import LLMRunInterrupted
from run_clinic_delay_week import FORK, HOURS, PROBES, RESIDENTS, clock, load_resume, save_resume, slot_dir, verify_file


def test_all_ten_people_have_a_complete_week_with_two_independent_probes(tmp_path):
    hours = len(RESIDENTS) * (FORK-HOURS[0] + HOURS[-1]+1-FORK)
    assert hours + 720 == 10 * 7 * 24
    assert clock(FORK) == (4,9)
    assert sorted((step-FORK, clock(step)) for step in PROBES) == [(24,(5,9)),(72,(7,9))]
    assert slot_dir(tmp_path,'self_failure','probe',105) != slot_dir(tmp_path,'self_failure','main',105)
    assert slot_dir(tmp_path,'self_success','main',105) != slot_dir(tmp_path,'self_failure','main',105)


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
