"""SQLAlchemy engine and the tbl_media_video table (schema owned by platform-training-postgres/07-media.sql)."""
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    create_engine,
    func,
)
from sqlalchemy.dialects.postgresql import UUID

from app.config import settings

metadata = MetaData()

videos = Table(
    "tbl_media_video",
    metadata,
    Column("id_video", UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()),
    Column("title", String(200), nullable=False),
    Column("description", String(2000)),
    Column("status", String(20), nullable=False),
    Column("error", String(4000)),
    Column("duration_seconds", Numeric(10, 3)),
    Column("width", Integer),
    Column("height", Integer),
    Column("renditions", String(500)),
    Column("original_filename", String(500)),
    Column("size_bytes", BigInteger),
    Column("credit", String(1000)),
    Column("source_url", String(1000)),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("heartbeat_at", DateTime),
    Column("processing_started_at", DateTime),
    Column("processing_finished_at", DateTime),
    Column("create_at", DateTime, nullable=False, server_default=func.now()),
    Column("create_by", BigInteger),
    Column("update_at", DateTime, nullable=False, server_default=func.now()),
    Column("update_by", BigInteger),
)

UPLOADED, PROCESSING, READY, FAILED = "UPLOADED", "PROCESSING", "READY", "FAILED"

engine = create_engine(
    settings.database_url,
    pool_size=5,
    max_overflow=5,
    pool_pre_ping=True,
    pool_recycle=1800,
    connect_args={"application_name": "platform-training-server"},
)
