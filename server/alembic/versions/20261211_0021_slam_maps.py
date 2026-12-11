"""로봇이 올린 SLAM 지도와 금지구역(keepout)을 저장해요."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261211_0021"
down_revision = "20261209_0020"
branch_labels = None
depends_on = None

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    op.create_table(
        "slam_maps",
        sa.Column("id", ID, sa.Identity(always=True), nullable=False),
        sa.Column("robot_id", ID, nullable=False),
        sa.Column("park_id", ID, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("resolution", sa.Double(), nullable=False),
        sa.Column("origin_x", sa.Double(), nullable=False),
        sa.Column("origin_y", sa.Double(), nullable=False),
        sa.Column("origin_yaw", sa.Double(), nullable=False, server_default="0"),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("negate", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("occupied_thresh", sa.Double(), nullable=False),
        sa.Column("free_thresh", sa.Double(), nullable=False),
        sa.Column("image", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["robot_id"], ["robots.id"]),
        sa.ForeignKeyConstraint(["park_id"], ["parks.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("resolution > 0", name="slam_map_resolution"),
        sa.CheckConstraint("width > 0 AND height > 0", name="slam_map_size"),
    )
    op.create_index("ix_slam_maps_robot_created", "slam_maps", ["robot_id", "created_at"])
    op.create_table(
        "keepout_zones",
        sa.Column("id", ID, sa.Identity(always=True), nullable=False),
        sa.Column("slam_map_id", ID, nullable=False),
        sa.Column("robot_id", ID, nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="proposed"),
        sa.Column("rects", DOCUMENT, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("blocked_cells", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("decided_by", ID, nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["slam_map_id"], ["slam_maps.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["robot_id"], ["robots.id"]),
        sa.ForeignKeyConstraint(["decided_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("source IN ('auto', 'manual')", name="keepout_zone_source"),
        sa.CheckConstraint("status IN ('proposed', 'applied', 'dismissed', 'replaced')", name="keepout_zone_status"),
    )
    op.create_index("ix_keepout_zones_robot_status", "keepout_zones", ["robot_id", "status"])
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE slam_maps ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE keepout_zones ENABLE ROW LEVEL SECURITY")


def downgrade():
    op.drop_index("ix_keepout_zones_robot_status", table_name="keepout_zones")
    op.drop_table("keepout_zones")
    op.drop_index("ix_slam_maps_robot_created", table_name="slam_maps")
    op.drop_table("slam_maps")
