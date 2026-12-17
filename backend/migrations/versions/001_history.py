from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = "001"
down_revision = None


def upgrade():
    op.create_table(
        "users",
        sa.Column("name", sa.String(48), primary_key=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner", sa.String(48), sa.ForeignKey("users.name"), nullable=False, index=True),
    )
    op.create_table(
        "turns",
        sa.Column("request_id", sa.String(36), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("conversations.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("question", sa.String(500)),
        sa.Column("created", DATETIME(fsp=6), index=True),
        sa.Column("packet", sa.JSON),
    )
    op.create_table(
        "query_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("request_id", sa.String(36), sa.ForeignKey("turns.request_id")),
        sa.Column("snapshot", sa.JSON),
    )


def downgrade():
    raise RuntimeError("保留历史记录，禁止自动删除")
