"""An experimentally assigned family guidance offer for one resident, task and hour."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from ..support_protocol import SupportRequest, SupportResponse


_FACTS = {
    "available": "手机由您自己操作。这个小时，如果您需要家人一步一步讲解登录，家人现在可以指导您。",
    "unavailable": "手机由您自己操作。这个小时，如果您需要家人一步一步讲解登录，家人现在无法指导您。",
}


def guidance_description(base_description: str, condition: str) -> str:
    if not base_description or condition not in _FACTS:
        raise ValueError("Guidance requires a concrete task and an available or unavailable condition")
    return base_description + _FACTS[condition]


@dataclass(frozen=True)
class GuidanceOffer:
    condition: str
    resident_id: int
    helper_id: int
    task_id: str
    day: int
    hour: int

    def matches(self, request: SupportRequest) -> bool:
        return (
            self.resident_id == request.requester_agent_id and self.helper_id == request.helper_agent_id
            and self.task_id == request.task_id and request.task_family == "account_login_verification"
            and self.day == request.day and self.hour == int(request.tick // 3600)
        )


_CURRENT_OFFER: ContextVar[GuidanceOffer | None] = ContextVar("current_family_guidance_offer", default=None)


@contextmanager
def assigned_guidance(offer: GuidanceOffer):
    if offer.condition not in _FACTS:
        raise ValueError("Unknown family guidance condition")
    token = _CURRENT_OFFER.set(offer)
    try:
        yield
    finally:
        _CURRENT_OFFER.reset(token)


def assigned_guidance_response(request: SupportRequest) -> SupportResponse | None:
    offer = _CURRENT_OFFER.get()
    if offer is None or not offer.matches(request):
        return None
    identity = dict(request_id=request.request_id, requester_agent_id=request.requester_agent_id,
                    helper_agent_id=request.helper_agent_id, source="assigned_family_guidance",
                    audit_status="ok", confidence=1.0)
    if offer.condition == "unavailable":
        # An assigned, observed absence. A technical transport error has a different audit status.
        return SupportResponse(**identity, rationale="Family member unavailable during this hour.")
    return SupportResponse(
        **identity, responded=True, support_style="enabling", instruction_quality="high",
        autonomy_preservation="high", proxy_completion_level="none", emotional_tone="patient",
        response_delay="immediate",
        response_text="您拿着手机。先打开社区服务平台，点登录，再按页面提示自己输入验证码。"
                      "哪一步看不清就停一下告诉我，我可以再讲一遍。",
    )
