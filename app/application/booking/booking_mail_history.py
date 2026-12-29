"""Email history of one booking: finished sends plus jobs still in the queue."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models import BookingMailLog, MailJob


async def list_booking_emails(db: AsyncSession, booking_id: int) -> list[dict[str, Any]]:
    """Newest first. A queued job has status ``pending``."""
    # The queue only holds unsent mail, so it is small enough to read whole.
    jobs = (await db.scalars(select(MailJob).order_by(MailJob.id.desc()))).all()
    pending = [
        {
            "kind": job.payload.get("kind") or "",
            "recipient": (job.payload.get("to") or [""])[0],
            "status": "pending",
            "error": job.last_error,
            "at": job.created_at,
        }
        for job in jobs
        if job.payload.get("booking_id") == booking_id
    ]
    logs = await db.scalars(
        select(BookingMailLog)
        .where(BookingMailLog.booking_id == booking_id)
        .order_by(BookingMailLog.id.desc())
    )
    return pending + [
        {
            "kind": log.kind,
            "recipient": log.recipient,
            "status": log.status,
            "error": log.error,
            "at": log.created_at,
        }
        for log in logs
    ]
