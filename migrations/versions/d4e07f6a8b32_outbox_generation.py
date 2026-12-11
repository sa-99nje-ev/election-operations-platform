"""M04: durable delivery generation and explicit dispatch outcomes."""
import sqlalchemy as sa
from alembic import op

revision = "d4e07f6a8b32"
down_revision = "c3d06e5f7a21"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("outbox_events", sa.Column("delivery_generation", sa.Integer(), server_default="0", nullable=False))
    op.add_column("outbox_events", sa.Column("last_dispatch_outcome", sa.Text(), nullable=True))
    # Fence every pre-M04 queued job. New records use the default generation 0.
    # Existing processing leases and attempt history are preserved.
    op.execute("UPDATE outbox_events SET delivery_generation = 1")
    op.execute("ALTER TABLE outbox_events ADD CONSTRAINT ck_outbox_generation_nonnegative CHECK (delivery_generation >= 0) NOT VALID")
    op.execute("ALTER TABLE outbox_events ADD CONSTRAINT ck_outbox_status CHECK (status IN ('PENDING','PROCESSING','RETRY','PROCESSED','FAILED')) NOT VALID")
    op.execute("ALTER TABLE outbox_events VALIDATE CONSTRAINT ck_outbox_generation_nonnegative")
    op.execute("ALTER TABLE outbox_events VALIDATE CONSTRAINT ck_outbox_status")


def downgrade():
    # A schema rollback would erase fencing history. Refuse if any new-format
    # delivery might exist; restore an independently verified backup instead.
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM outbox_events WHERE delivery_generation > 1 OR last_dispatch_outcome IS NOT NULL)")):
        raise RuntimeError("Outbox fencing downgrade blocked: delivery history requires operator review")
    op.execute("UPDATE outbox_events SET status='PENDING' WHERE status='RETRY'")
    op.drop_constraint("ck_outbox_status", "outbox_events", type_="check")
    op.drop_constraint("ck_outbox_generation_nonnegative", "outbox_events", type_="check")
    op.drop_column("outbox_events", "last_dispatch_outcome")
    op.drop_column("outbox_events", "delivery_generation")
