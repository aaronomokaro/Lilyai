import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func

from app.core.database import Base


class Output(Base):
    __tablename__ = "outputs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    organisation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organisations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    output_type = Column(String(100), nullable=False)
    format = Column(String(20), nullable=False)
    # The generated text. Outputs are stored in the database; s3_key is only
    # set on older outputs created before that (read from S3 until expiry).
    content = Column(Text, nullable=True)
    s3_key = Column(String(500), nullable=True)
    status = Column(String(50), nullable=False, default="generating")
    is_permanent = Column(Boolean, nullable=False, default=False)
    expires_at = Column(DateTime, nullable=True)
    output_metadata = Column(JSONB, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
