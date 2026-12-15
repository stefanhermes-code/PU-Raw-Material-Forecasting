"""Private, content-addressed originals. No original depends on a host filesystem."""
from __future__ import annotations

import hashlib
import mimetypes
import re
from datetime import datetime, timezone

from sqlalchemy import select
from app.db.models import OriginalDocumentModel
from app.ingestion.raw_store import RawEvidenceRef


class OriginalDamaged(ValueError):
    pass


def location(digest: str) -> str:
    return f"database://original_document/{digest}"


def metadata(row) -> dict:
    return {"content_hash": row.content_hash, "file_name": row.file_name,
            "content_type": row.content_type, "byte_size": row.byte_size,
            "created_at": row.created_at.isoformat(), "content_location": location(row.content_hash)}


def verified(row) -> bytes:
    data = bytes(row.content)
    if len(data) != row.byte_size or hashlib.sha256(data).hexdigest() != row.content_hash:
        raise OriginalDamaged("The saved original failed its integrity check; it cannot be downloaded.")
    return data


class OriginalDocuments:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def keep(self, file_name: str, content: bytes) -> dict:
        if not content:
            raise ValueError("no file was sent")
        # A label, never a path; controls must not enter a download header either.
        name = str(file_name or "document").replace("\\", "/").split("/")[-1]
        name = "".join(c for c in name if c.isprintable())[:240] or "document"
        digest = hashlib.sha256(content).hexdigest()
        values = dict(content_hash=digest, file_name=name, content=content, byte_size=len(content),
                      content_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                      created_at=datetime.now(timezone.utc))
        with self.session_factory() as session:
            # Both supported stores provide atomic deduplication, including concurrent uploads.
            if session.bind.dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            session.execute(insert(OriginalDocumentModel).values(**values).on_conflict_do_nothing(
                index_elements=["content_hash"]))
            row = session.get(OriginalDocumentModel, digest)
            verified(row)
            answer = metadata(row)
            session.commit()
            return answer

    def listed(self) -> list[dict]:
        # Select metadata only: listing must not pull every binary into memory.
        fields = [OriginalDocumentModel.content_hash, OriginalDocumentModel.file_name,
                  OriginalDocumentModel.content_type, OriginalDocumentModel.byte_size,
                  OriginalDocumentModel.created_at]
        with self.session_factory() as session:
            return [metadata(row) for row in session.execute(select(*fields).order_by(
                OriginalDocumentModel.created_at.desc(), OriginalDocumentModel.content_hash).limit(100))]

    def read(self, digest: str):
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            return None
        with self.session_factory() as session:
            row = session.get(OriginalDocumentModel, digest)
            return None if row is None else (metadata(row), verified(row))


class OriginalDocumentRawStore:
    """Per-import runner store. Other collection evidence retains its own storage policy."""
    def __init__(self, session_factory, file_name):
        self.documents = OriginalDocuments(session_factory)
        self.file_name = file_name

    def put(self, payload: bytes, content_type: str) -> RawEvidenceRef:
        saved = self.documents.keep(self.file_name, payload)
        return RawEvidenceRef(saved["content_hash"], saved["content_location"])
