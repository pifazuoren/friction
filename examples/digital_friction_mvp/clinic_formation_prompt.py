"""Keep the engine's persistent stage ID out of the simulated current-service description."""
from contextlib import contextmanager
import re
from unittest.mock import patch

from proto.llm_trace import LLMQueryTrace


# Both current-environment sections are flat JSON objects in the native wire formats.
_SECTIONS = {
    'task_appraisal': re.compile(r'("World / Stage Context"\s*:\s*\{)([^{}]*)(\})'),
    'helper': re.compile(r'("env_context"\s*:\s*\{)([^{}]*)(\})'),
}
_STAGE_FIELD = re.compile(r'("(?:stage_key|digital_stage)"\s*:\s*)"baseline_low_friction:steady"')


def current_stage_dialog(module, dialog):
    section = _SECTIONS.get(module)
    if section is None:
        return dialog

    def neutral_section(match):
        fields = _STAGE_FIELD.sub(r'\1"steady"', match[2])
        return match[1] + fields + match[3]

    return [
        {**message, 'content': section.sub(neutral_section, message['content'])}
        if message['role'] == 'user' else message for message in dialog
    ]


@contextmanager
def neutral_stage_labels():
    """Normalize current administrative labels before the application logs and sends the request."""
    native = LLMQueryTrace.request

    async def request(query, phase, attempt, **kwargs):
        kwargs['dialog'] = current_stage_dialog(query.module, kwargs['dialog'])
        return await native(query, phase, attempt, **kwargs)

    with patch.object(LLMQueryTrace, 'request', request):
        yield
