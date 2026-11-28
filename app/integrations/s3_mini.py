"""Integration stub for S3-MINI, the member mini-program work order.

The mini-program is delivered separately.  Until its notify endpoint exists,
the tick writes one row per event into the academy_notification_outbox table
(same transaction as the status change) and this stub logs the payload.  The
mini-program team only has to poll or subscribe that table; nothing else about
this worker changes.

Integration points (see README section "S3-MINI integration"):
  * consume academy_notification_outbox where delivered_at is null
  * session status values are the strings in AcademySessionStatus
  * enrollment status values are the strings in AcademyEnrollmentStatus
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.models.academy import NotificationOutbox

logger = logging.getLogger(__name__)

# Event names the mini-program may subscribe to.
EVENT_SESSION_STATUS_CHANGED = "academy.session.status_changed"
EVENT_ENROLLMENT_ABSENT = "academy.enrollment.absent"


def enqueue(
    *,
    org_id: str,
    site_id: str,
    session_id: str,
    event: str,
    payload: dict[str, Any],
    occurred_at,
) -> NotificationOutbox:
    """Build (but do not add) an outbox row for the current unit of work."""

    return NotificationOutbox(
        org_id=org_id,
        site_id=site_id,
        session_id=session_id,
        event=event,
        payload_json=json.dumps(payload, ensure_ascii=False, sort_keys=True),
        created_by="academy_session_tick",
    )


def deliver_pending(session_factory, limit: int = 200) -> int:
    """Reference consumer used by the mini-program side; returns rows sent.

    The real implementation lives in the mini-program service; this one simply
    drains rows so the outbox does not grow without bound in local runs.  A
    mini-program implementation replaces the body with its own HTTP client.
    """

    from sqlalchemy import select

    session = session_factory()
    try:
        rows = session.scalars(
            select(NotificationOutbox)
            .where(NotificationOutbox.delivered_at.is_(None))
            .limit(limit)
        ).all()
        for row in rows:
            logger.info("s3-mini stub deliver %s %s", row.event, row.session_id)
            row.delivered_at = row.created_at
        session.commit()
        return len(rows)
    finally:
        session.close()
