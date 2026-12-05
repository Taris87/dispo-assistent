"""Decisions from the web app: overview and offers page (WP 2.4; ARCHITECTURE 24.1, 24.3).

The web app has no decision logic of its own: it calls the use case that Telegram uses
(`worker.decisions`) with source WEB and the key of its one-time action token (DATA_MODEL 3.12).
The web layer checks the token against the session (`web.security.action_token_key`); a token
that this session did not make for this candidate arrives here as `key=None` and is refused with
`admin_actions` (WEB, DENIED, reason INVALID_TOKEN) and ACTION_DENIED (SECURITY T5).

Opening the overview or the offers page needs one of the decision rights; a refusal is audited
(`worker.web_actions.may_open`).
"""

from __future__ import annotations

import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispo_assistent.core.clock import Clock
from dispo_assistent.matching.schemas import RejectionReason
from dispo_assistent.persons.permissions import check_person_permission
from dispo_assistent.persons.schemas import AdminAction
from dispo_assistent.telegram.schemas import ActionResult, ActionSource
from dispo_assistent.worker import decisions
from dispo_assistent.worker.decisions import Decision, DecisionResult, Origin
from dispo_assistent.worker.web_actions import may_open

VIEW_RIGHTS = (AdminAction.UEBERNEHMEN, AdminAction.ABLEHNEN)
INVALID_TOKEN = "INVALID_TOKEN"  # noqa: S105 - a reason code, no secret


async def may_open_offers(
    session: AsyncSession, clock: Clock, person_id: uuid.UUID, *, page: str
) -> bool:
    """Overview and offers page need one of the decision rights; a refusal is audited."""
    return await may_open(session, clock, person_id, VIEW_RIGHTS, page=page)


async def decide(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    person_id: uuid.UUID,
    candidate_id: uuid.UUID,
    decision: Decision,
    key: str | None,
    *,
    reason: RejectionReason | None = None,
) -> DecisionResult:
    """A decision from the web app, each try in its own transaction; `reason` is the answer to
    „Grund“ after „Ablehnen“ (WP 2.6)."""
    origin = Origin(ActionSource.WEB, key, person_id)
    try:
        async with sessions() as session, session.begin():
            if key is None:
                await decisions.record(
                    session,
                    clock,
                    origin,
                    decision.action,
                    ActionResult.DENIED,
                    candidate_id=candidate_id,
                    payload={"reason": INVALID_TOKEN},
                )
                return DecisionResult(ActionResult.DENIED, reason=INVALID_TOKEN)
            permission = await check_person_permission(session, person_id, decision.action)
            return await decisions.decide(
                session, clock, origin, decision, candidate_id, permission, reason=reason
            )
    except IntegrityError:  # the same token arrived twice at the same time (T4)
        async with sessions() as session, session.begin():
            await decisions.record_duplicate(session, clock, origin, decision.action)
        return DecisionResult(ActionResult.DUPLICATE)
