import logging

from fastapi import Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db, get_db_with_user
from app.core.security import verify_token
from app.models.organisation import User

logger = logging.getLogger(__name__)
settings = get_settings()


def _email_from_token(payload: dict) -> str | None:
    """
    Email from the access token: the namespaced custom claim set by the Auth0
    post-login Action, falling back to a plain "email" claim. None if absent.
    """
    email = payload.get(settings.AUTH0_EMAIL_CLAIM) or payload.get("email")
    if isinstance(email, str) and email.strip():
        return email.strip()
    return None


def _backfill_email(db: Session, user: User, email: str) -> None:
    """
    Save the token's email on a user whose email is still NULL (accounts
    provisioned before the token carried one). Runs under the user's own RLS
    identity so the strict users_self_isolation policy permits the update.
    Never fails the request: if the email is already taken by another account
    (unique constraint), log it and carry on with email left NULL.
    """
    # End the lookup transaction so the next one starts with the RLS identity
    # applied by the after_begin listener.
    db.commit()
    db._rls_user_id = str(user.id)
    db._rls_org_id = str(user.organisation_id) if user.organisation_id else None
    try:
        db.execute(
            text(
                "UPDATE users SET email = :email, updated_at = NOW() "
                "WHERE id = :id AND email IS NULL"
            ),
            {"email": email, "id": user.id},
        )
        db.commit()
        user.email = email
    except IntegrityError:
        db.rollback()
        logger.warning(
            "Email backfill skipped for user %s: email already used by another account",
            user.id,
        )
    finally:
        # This session is shared with any other get_db dependency in the
        # request; don't leave the RLS identity on it.
        db._rls_user_id = None
        db._rls_org_id = None


async def get_current_user(
    payload: dict = Depends(verify_token),
    db: Session = Depends(get_db),
) -> User:
    auth0_id = payload.get("sub")

    if not auth0_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    email = _email_from_token(payload)

    user = (
        db.query(User)
        .from_statement(text("SELECT * FROM get_user_by_auth0_id(:auth0_id)"))
        .params(auth0_id=auth0_id)
        .first()
    )

    if user and not user.email and email:
        _backfill_email(db, user, email)

    if not user:
        # Auto-provision user + beta subscription on first login via a
        # controlled SECURITY DEFINER function - the only path allowed to
        # create accounts under the strict users-table RLS policy.
        # provision_user creates the subscription too, in the same transaction;
        # do not insert another one here.
        # TODO: switch provision_user to real Free tier defaults once beta ends
        # and paid tiers go live
        # Email may be absent (Action not deployed, unverified email, M2M
        # tokens); it is backfilled on a later request once the token has one.
        user = (
            db.query(User)
            .from_statement(text("SELECT * FROM provision_user(:auth0_id, :email)"))
            .params(auth0_id=auth0_id, email=email)
            .first()
        )
        db.commit()

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        )

    return user


def get_rls_db(
    current_user: User = Depends(get_current_user),
):
    db_gen = get_db_with_user(
        user_id=str(current_user.id),
        organisation_id=(
            str(current_user.organisation_id) if current_user.organisation_id else None
        ),
    )
    db = next(db_gen)
    try:
        yield db
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass


async def get_test_user(db: Session = Depends(get_db)) -> User:
    # TEMPORARY - remove before production
    # Creates or retrieves a test user for local development
    import uuid

    from app.models.organisation import User

    test_user = db.query(User).filter(User.email == "test@lilyai.dev").first()

    if not test_user:
        test_user = User(
            id=uuid.uuid4(),
            email="test@lilyai.dev",
            auth0_id="test|local_dev",
            is_active=True,
            role="admin",
        )
        db.add(test_user)
        db.commit()

    return test_user
