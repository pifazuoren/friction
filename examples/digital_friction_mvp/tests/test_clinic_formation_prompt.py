from clinic_formation_prompt import current_stage_dialog


def test_only_current_environment_has_neutral_stage_name():
    packet = ('{"World / Stage Context": {"stage_key": "baseline_low_friction:steady", '
              '"digital_stage":"baseline_low_friction:steady","assist_level":0}, '
              '"history":{"stage_key":"baseline_low_friction:steady"}}')
    system = {'role': 'system', 'content': 'Judge for yourself'}
    original = [system, {'role': 'user', 'content': packet}]
    result = current_stage_dialog('task_appraisal', original)
    assert original[1]['content'] == packet
    assert result[0] == system
    assert result[1]['content'] == packet.replace('baseline_low_friction:steady', 'steady', 2)
    assert current_stage_dialog('app_plan', original) is original


def test_family_sees_the_assigned_numeric_conditions():
    packet = '{"env_context":{"digital_stage":"baseline_low_friction:steady", "friction_level":3, "human_support_level":0}}'
    masked, = current_stage_dialog('helper', [{'role': 'user', 'content': packet}])
    assert masked['content'] == packet.replace('baseline_low_friction:steady', 'steady')
