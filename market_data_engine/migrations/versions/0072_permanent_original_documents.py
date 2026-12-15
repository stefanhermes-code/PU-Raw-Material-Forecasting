"""Retain exact imported originals independently of application disks."""
from alembic import op
import sqlalchemy as sa

revision = "0072_original_documents_durable"
down_revision = "0071_a_province_is_not_a_market"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("original_document",
        sa.Column("content_hash", sa.String(64), primary_key=True),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("content_type", sa.String(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_original_document_created_at", "original_document", ["created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE original_document ADD CONSTRAINT original_document_bytes_intact "
                   "CHECK (byte_size > 0 AND byte_size = octet_length(content) "
                   "AND content_hash = encode(sha256(content), 'hex'))")
        op.execute("ALTER TABLE original_document ENABLE ROW LEVEL SECURITY")
        op.execute("REVOKE ALL ON TABLE original_document FROM PUBLIC, anon, authenticated")


def downgrade():
    # Retention is deliberate: a rollback must not erase irreplaceable originals.
    raise RuntimeError("Original documents must be explicitly preserved before removing their archive.")
