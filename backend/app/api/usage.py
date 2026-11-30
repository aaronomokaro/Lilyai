import datetime
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, get_rls_db
from app.models.analytics import UserDailyStats
from app.models.audit import Notification
from app.models.conversation import Query
from app.models.document import Document
from app.models.organisation import User
from app.models.subscription import Subscription

router = APIRouter(prefix="/usage", tags=["usage"])

# Limits for users with no subscription row. max_documents has no defined
# free-tier value yet, so it is reported as None (unlimited/undefined).
FREE_PLAN_LIMITS = {
    "queries_per_day": 5,
    "queries_per_month": 100,
    "max_documents": None,
    "storage_limit_mb": 100,
}


@router.get("/")
async def get_usage(
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    """
    Usage and limits for the current user. Same shape whether or not the user
    has a subscription (matches the frontend UsageStats type). The flat
    queries_used_* / queries_limit_* / storage_*_mb fields are kept for
    backwards compatibility.
    """
    subscription = (
        db.query(Subscription).filter(Subscription.user_id == current_user.id).first()
    )

    if subscription:
        plan = subscription.plan
        limits = {
            "queries_per_day": subscription.queries_per_day,
            "queries_per_month": subscription.queries_per_month,
            "max_documents": subscription.max_documents,
            "storage_limit_mb": subscription.storage_limit_mb,
        }
    else:
        plan = "free"
        limits = dict(FREE_PLAN_LIMITS)

    queries_today, queries_month = await _query_counts(db, current_user)

    # Same filter as GET /documents, so the count matches the library.
    documents_count, storage_bytes = (
        db.query(
            func.count(Document.id),
            func.coalesce(func.sum(Document.file_size_bytes), 0),
        )
        .filter(
            Document.user_id == current_user.id,
            Document.is_active == True,
        )
        .one()
    )
    storage_bytes = int(storage_bytes)

    return {
        "plan": plan,
        "queries_today": queries_today,
        "queries_month": queries_month,
        "documents_count": int(documents_count),
        "storage_bytes": storage_bytes,
        "limits": limits,
        # Legacy flat fields - kept for now for any existing consumers.
        "queries_used_today": queries_today,
        "queries_limit_daily": limits["queries_per_day"],
        "queries_used_month": queries_month,
        "queries_limit_monthly": limits["queries_per_month"],
        "storage_used_mb": round(storage_bytes / (1024 * 1024), 2),
        "storage_limit_mb": limits["storage_limit_mb"],
        "tokens_month": _token_totals(db, current_user),
    }


def cache_hit_rate(input_tokens: int, cache_read: int, cache_write: int) -> float:
    """Share of all input tokens that were read from the prompt cache."""
    total = input_tokens + cache_read + cache_write
    return round(cache_read / total, 3) if total else 0.0


def _token_totals(db: Session, current_user: User) -> dict:
    """Answer-model tokens this month, including prompt-cache reads and writes."""
    today = datetime.date.today()
    month_start = datetime.datetime(today.year, today.month, 1)
    input_tokens, output_tokens, cache_read, cache_write = (
        db.query(
            func.coalesce(func.sum(Query.tokens_input), 0),
            func.coalesce(func.sum(Query.tokens_output), 0),
            func.coalesce(func.sum(Query.tokens_cache_read), 0),
            func.coalesce(func.sum(Query.tokens_cache_write), 0),
        )
        .filter(Query.user_id == current_user.id, Query.created_at >= month_start)
        .one()
    )
    input_tokens, output_tokens = int(input_tokens), int(output_tokens)
    cache_read, cache_write = int(cache_read), int(cache_write)
    return {
        "input": input_tokens,
        "output": output_tokens,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "cache_hit_rate": cache_hit_rate(input_tokens, cache_read, cache_write),
    }


async def _query_counts(db: Session, current_user: User) -> tuple[int, int]:
    """Queries today / this month: Redis real-time counters, falling back to DB."""
    today = datetime.date.today()
    year_month = today.strftime("%Y-%m")

    # Read real-time counts from Redis first
    import redis.asyncio as aioredis

    from app.core.config import get_settings

    settings = get_settings()

    redis = await aioredis.from_url(settings.REDIS_URL)

    queries_today_raw = await redis.get(f"queries:day:{current_user.id}:{today}")
    queries_month_raw = await redis.get(f"queries:month:{current_user.id}:{year_month}")

    await redis.aclose()

    queries_today = int(queries_today_raw) if queries_today_raw else 0
    queries_month = int(queries_month_raw) if queries_month_raw else 0

    # Fall back to database if Redis has no data
    if queries_today == 0:
        daily_stats = (
            db.query(UserDailyStats)
            .filter(
                UserDailyStats.user_id == current_user.id,
                UserDailyStats.date == today,
            )
            .first()
        )
        queries_today = daily_stats.queries_count if daily_stats else 0

    if queries_month == 0:
        monthly_total = (
            db.query(func.sum(UserDailyStats.queries_count))
            .filter(
                UserDailyStats.user_id == current_user.id,
                UserDailyStats.date >= datetime.date(today.year, today.month, 1),
            )
            .scalar()
            or 0
        )
        queries_month = int(monthly_total)

    return queries_today, queries_month


@router.get("/notifications")
async def get_notifications(
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    notifications = (
        db.query(Notification)
        .filter(
            Notification.user_id == current_user.id,
            Notification.is_read == False,
        )
        .order_by(Notification.created_at.desc())
        .limit(20)
        .all()
    )

    return [
        {
            "id": str(n.id),
            "type": n.type,
            "title": n.title,
            "message": n.message,
            "is_read": n.is_read,
            "created_at": n.created_at.isoformat(),
        }
        for n in notifications
    ]


@router.patch("/notifications/{notification_id}/read", status_code=204)
async def mark_notification_read(
    notification_id: uuid.UUID,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    notification = (
        db.query(Notification)
        .filter(
            Notification.id == notification_id,
            Notification.user_id == current_user.id,
        )
        .first()
    )

    if not notification:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification not found.",
        )

    notification.is_read = True
    db.commit()
