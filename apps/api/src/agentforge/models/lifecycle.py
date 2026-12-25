from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.base import Base, IdMixin, TenantMixin, str_enum


class ExportStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


class DataExport(TenantMixin, IdMixin, Base):
    """A file with an organization's data. It is made for one person, who alone can download it."""

    __tablename__ = "data_exports"

    requested_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[ExportStatus] = mapped_column(str_enum(ExportStatus, "status"))
    storage_key: Mapped[str | None] = mapped_column(String(200))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    finished_at: Mapped[datetime | None]
    # The row and its file are removed after this time.
    expires_at: Mapped[datetime]
