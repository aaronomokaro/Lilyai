import datetime
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.services.conversation_service import build_citations
from app.services.document_lifecycle import annotate_citations
from app.core.dependencies import get_current_user, get_rls_db
from app.models.organisation import User
from app.models.output import Output
from app.services.s3_service import download_document, generate_presigned_url

router = APIRouter(prefix="/outputs", tags=["outputs"])

EXPIRED_DETAIL = (
    "This output has expired. Free and Starter plan outputs are available for 24 hours."
)


def _is_expired(output: Output) -> bool:
    return bool(output.expires_at and output.expires_at < datetime.datetime.utcnow())


def _title(output: Output) -> str:
    meta = output.output_metadata or {}
    return meta.get("output_type_label") or output.output_type.replace("_", " ").title()


def _summary(output: Output) -> dict:
    return {
        "id": str(output.id),
        "title": _title(output),
        "output_type": output.output_type,
        "format": output.format,
        "status": output.status,
        "is_permanent": output.is_permanent,
        "expires_at": output.expires_at.isoformat() if output.expires_at else None,
        "is_expired": _is_expired(output),
        "created_at": output.created_at.isoformat(),
    }


def _get_ready_output(output_id: uuid.UUID, db: Session, current_user: User) -> Output:
    output = (
        db.query(Output)
        .filter(
            Output.id == output_id,
            Output.user_id == current_user.id,
            Output.status == "ready",
        )
        .first()
    )

    if not output:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Output not found.",
        )

    if _is_expired(output):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=EXPIRED_DETAIL)

    return output


@router.get("/")
async def list_outputs(
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    outputs = (
        db.query(Output)
        .filter(Output.user_id == current_user.id)
        .order_by(Output.created_at.desc())
        .all()
    )

    return [_summary(output) for output in outputs]


@router.get("/{output_id}")
async def get_output(
    output_id: uuid.UUID,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    """A stored output with its full text, for the viewer and the chat."""
    output = _get_ready_output(output_id, db, current_user)

    if not output.s3_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Output content not found.",
        )

    try:
        content = (await download_document(output.s3_key)).decode("utf-8")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not load the output content. Please try again.",
        )

    # Outputs created before citations were stored: parse them from the text.
    citations = [
        dict(c)
        for c in (
            (output.output_metadata or {}).get("citations")
            or build_citations(content, [])
        )
    ]
    annotate_citations(db, [citations])

    return {
        **_summary(output),
        "content": content,
        "citations": citations,
    }


@router.get("/{output_id}/download")
async def get_download_url(
    output_id: uuid.UUID,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    output = _get_ready_output(output_id, db, current_user)

    download_url = await generate_presigned_url(
        s3_key=output.s3_key,
        expiry_seconds=900,
    )

    return {
        "output_id": str(output_id),
        "download_url": download_url,
        "expires_in_seconds": 900,
    }
