import uuid

from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from sqlalchemy.orm import Session

from app.core.cache import cache_get, key_subscription
from app.core.database import get_db
from app.core.dependencies import get_current_user, get_rls_db
from app.core.idempotency import check_idempotency, save_idempotent_response
from app.models.document import Document
from app.models.organisation import User
from app.models.processing import ProcessingJob
from app.models.subscription import Subscription
from app.services import document_lifecycle as lifecycle
from app.services.document_extractor import get_page_count
from app.services.document_validator import validate_document
from app.services.s3_service import build_s3_key, upload_document
from app.workers.document_processor import process_document

router = APIRouter(prefix="/documents", tags=["documents"])


async def get_user_subscription(user: User, db: Session) -> Subscription:
    subscription = (
        db.query(Subscription).filter(Subscription.user_id == user.id).first()
    )

    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active subscription found.",
        )

    return subscription


@router.post("/upload", status_code=202)
async def upload_document_endpoint(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    cached = await check_idempotency(
        prefix="document_upload",
        user_id=str(current_user.id),
        request=request,
    )
    if cached:
        return cached

    file_content = await file.read()
    subscription = await get_user_subscription(current_user, db)

    from app.services.document_validator import validate_file_type

    mime_type = validate_file_type(file_content, file.filename)
    page_count = get_page_count(file_content, mime_type)

    mime_type = validate_document(
        file_content=file_content,
        filename=file.filename,
        max_size_mb=subscription.max_file_size_mb,
        max_pages=subscription.max_pages_per_doc,
        page_count=page_count,
    )

    doc_id = uuid.uuid4()
    org_id = (
        str(current_user.organisation_id)
        if current_user.organisation_id
        else str(current_user.id)
    )
    s3_key = build_s3_key(
        org_id=org_id,
        user_id=str(current_user.id),
        doc_id=str(doc_id),
        filename=file.filename,
    )

    await upload_document(
        file_content=file_content,
        s3_key=s3_key,
        content_type=mime_type,
    )

    document = Document(
        id=doc_id,
        user_id=current_user.id,
        organisation_id=current_user.organisation_id,
        filename=file.filename,
        original_filename=file.filename,
        file_type=mime_type,
        file_size_bytes=len(file_content),
        page_count=page_count,
        s3_key=s3_key,
        status="pending",
    )
    db.add(document)

    processing_job = ProcessingJob(
        document_id=doc_id,
        user_id=current_user.id,
        status="pending",
    )
    db.add(processing_job)
    db.commit()

    process_document.delay(
        document_id=str(doc_id),
        user_id=str(current_user.id),
        organisation_id=(
            str(current_user.organisation_id) if current_user.organisation_id else None
        ),
    )

    response_data = {
        "document_id": str(doc_id),
        "filename": file.filename,
        "status": "pending",
        "message": "Document uploaded successfully. Processing will begin shortly.",
    }

    await save_idempotent_response(
        prefix="document_upload",
        user_id=str(current_user.id),
        request=request,
        response_data=response_data,
    )

    return response_data


@router.get("/search/")
async def search_documents(
    q: str,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    if not q or len(q.strip()) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Search query must be at least 2 characters.",
        )

    documents = (
        db.query(Document)
        .filter(
            Document.user_id == current_user.id,
            Document.is_active == True,
            Document.filename.ilike(f"%{q}%"),
        )
        .order_by(Document.created_at.desc())
        .limit(20)
        .all()
    )

    return [
        {
            "id": str(doc.id),
            "filename": doc.filename,
            "file_type": doc.file_type,
            "status": doc.status,
            "created_at": doc.created_at.isoformat(),
        }
        for doc in documents
    ]


def _document_json(doc: Document) -> dict:
    return {
        "id": str(doc.id),
        "filename": doc.filename,
        "file_type": doc.file_type,
        "file_size_bytes": doc.file_size_bytes,
        "page_count": doc.page_count,
        "status": doc.status,
        "doc_type": doc.doc_type,
        "state": doc.state,
        "archived_at": doc.archived_at.isoformat() if doc.archived_at else None,
        "created_at": doc.created_at.isoformat(),
    }


@router.get("/")
async def list_documents(
    state: Literal["active", "archived"] = "active",
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    """The library (active documents), or with state=archived the archive."""
    query = db.query(Document).filter(Document.user_id == current_user.id)
    if state == "archived":
        query = query.filter(
            Document.archived_at.isnot(None), Document.deleted_at.is_(None)
        ).order_by(Document.archived_at.desc())
    else:
        query = query.filter(Document.is_active == True).order_by(
            Document.created_at.desc()
        )
    return [_document_json(doc) for doc in query.all()]


def _owned_document(db: Session, user: User, document_id: uuid.UUID) -> Document:
    """The user's document unless it is deleted (deleted documents are gone)."""
    document = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.user_id == user.id,
            Document.deleted_at.is_(None),
        )
        .first()
    )
    if not document or document.state == lifecycle.STATE_DELETED:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )
    return document


def _lifecycle_http_error(e: lifecycle.LifecycleError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=e.message)


@router.get("/{document_id}")
async def get_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    # Archived documents can be opened (to restore or delete them); deleted
    # ones cannot.
    return _document_json(_owned_document(db, current_user, document_id))


@router.post("/{document_id}/archive")
async def archive_document(
    document_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    """Hide a document from search and every action, keeping its content."""
    document = _owned_document(db, current_user, document_id)
    try:
        lifecycle.archive_document(
            db, document, lifecycle.Actor.from_request(current_user, request)
        )
    except lifecycle.LifecycleError as e:
        raise _lifecycle_http_error(e)
    return _document_json(document)


@router.post("/{document_id}/restore")
async def restore_document(
    document_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    """Bring an archived document back into search and every action."""
    document = _owned_document(db, current_user, document_id)
    try:
        lifecycle.restore_document(
            db, document, lifecycle.Actor.from_request(current_user, request)
        )
    except lifecycle.LifecycleError as e:
        raise _lifecycle_http_error(e)
    return _document_json(document)


@router.delete("/{document_id}", status_code=204)
async def delete_document(
    document_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    """
    Delete a document (active or archived): its content is removed and its
    metadata row and an audit entry are kept. See document_lifecycle.
    """
    document = _owned_document(db, current_user, document_id)
    try:
        lifecycle.delete_document(
            db, document, lifecycle.Actor.from_request(current_user, request)
        )
    except lifecycle.LifecycleError as e:
        raise _lifecycle_http_error(e)
