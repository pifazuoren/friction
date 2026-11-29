from collections import Counter
from itertools import product

import pytest

from frozen_clinic_booking import CASES, CHANNEL, EXPERIENCES
from proto.app_entry.intention_contract import COMPACT_PLAN_V9
from proto.llm_trace import LLMRunInterrupted
from run_frozen_clinic_booking import PROTOCOL, joint_menu, schedule


def test_each_clock_has_three_interleaved_independent_opportunities_per_condition():
    design = schedule()
    assert len(design) == 27
    assert design == schedule()
    assert [s['trial'] for s in design] == [f'{i:02}' for i in range(1, 28)]
    assert Counter((s['case'], s['experience'], s['repeat']) for s in design) == {
        key: 1 for key in product(CASES, EXPERIENCES, (1, 2, 3))
    }
    for start in range(0, 27, 3):
        group = design[start:start+3]
        assert {s['case'] for s in group} == set(CASES)
        assert {s['experience'] for s in group} == set(EXPERIENCES)
    assert PROTOCOL['PROTO_TASK_PHONE_POLICY'] == 'combined'
    assert PROTOCOL['PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED'] == 'false'


def test_joint_menu_carries_voluntary_booking_and_ordinary_choices():
    case = dict(opportunity_id='opp-clinic')
    engage = f'engage_goal@o1@open:{CHANNEL}'
    actions = ['habitual_app@open:communication_social_context','no_app', engage, 'drop_goal@o1']
    packet = dict(schema_version=COMPACT_PLAN_V9, targets={'o1':'opp-clinic'}, actions=actions,
                  confidence_contract='annotate_v1', defer_options={'o1':['defer_goal@o1@82']})
    assert joint_menu(packet, case) == engage
    for required in actions:
        with pytest.raises(LLMRunInterrupted):
            joint_menu({**packet, 'actions':[a for a in actions if a != required]}, case)
    with pytest.raises(LLMRunInterrupted):
        joint_menu({**packet, 'actions':[*actions,'check_noticeboard@o1']}, case)
