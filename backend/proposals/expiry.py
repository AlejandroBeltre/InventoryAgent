"""When a proposal expires, and the job that expires those nobody decided on in time (FR-F6).

The job only tidies the states. It does not protect an approval: `states.change_state` checks the
time itself, so a job that is late, or never runs, lets nobody approve an old proposal.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.utils import timezone
from policies.services import load_policies

from .models import Proposal, State
from .states import IllegalTransition, change_state

logger = logging.getLogger(__name__)


class ExpiryFailed(RuntimeError):
    """Some proposals could not be expired. The log names them."""


def expires_at_of_new(now: datetime) -> datetime:
    """For a proposal of the current tenant that is made at `now`."""
    return now + timedelta(days=load_policies().for_category(None).proposal_expiry_days.value)


def expire_overdue() -> int:
    """For the current tenant: proposed -> expired when the time has passed. Returns how many.

    One that fails does not hold back the others: ExpiryFailed is raised after the last one."""
    overdue = Proposal.objects.filter(state=State.PROPOSED, expires_at__lte=timezone.now())
    expired = failed = 0
    for proposal_id, expires_at in overdue.order_by("pk").values_list("pk", "expires_at"):
        try:
            change_state(proposal_id, State.EXPIRED, actor=None, details={"expires_at": expires_at})
        except IllegalTransition:
            continue  # rejected or cancelled since the query, and that change is audited
        except Exception as exc:
            failed += 1
            logger.error("expiry of proposal %s failed: %s", proposal_id, type(exc).__name__)
            continue
        expired += 1
    if failed:
        raise ExpiryFailed(f"{failed} proposals")
    return expired
