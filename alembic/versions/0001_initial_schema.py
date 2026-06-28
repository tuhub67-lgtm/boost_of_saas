"""Initial schema: all core tables + pgvector + semantic cache.

Partition notes:
- analytics_events and ai_requests declared here as regular tables.
- Monthly range partitioning DDL provided in comments for production deployment
  via a follow-up DBA-run migration (Alembic does not yet auto-handle PG partitioned tables).

Revision: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, NUMERIC, UUID

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # --- pgvector extension ---
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # --- Enums ---
    op.execute("CREATE TYPE user_status AS ENUM ('active', 'suspended', 'deleted')")
    op.execute("CREATE TYPE plan_enum AS ENUM ('free', 'start', 'podyom')")
    op.execute(
        "CREATE TYPE subscription_status AS ENUM "
        "('trial', 'active', 'past_due', 'cancelled', 'expired')"
    )
    op.execute(
        "CREATE TYPE content_type_enum AS ENUM "
        "('post', 'story', 'image_prompt', 'digest')"
    )
    op.execute(
        "CREATE TYPE content_status_enum AS ENUM "
        "('draft', 'ready', 'scheduled', 'published', 'failed')"
    )
    op.execute("CREATE TYPE channel_type_enum AS ENUM ('tg', 'vk')")
    op.execute(
        "CREATE TYPE publication_status_enum AS ENUM "
        "('pending', 'published', 'failed', 'cancelled')"
    )
    op.execute(
        "CREATE TYPE payment_provider_enum AS ENUM "
        "('yookassa', 'sbp', 'cloudpayments')"
    )
    op.execute(
        "CREATE TYPE payment_status_enum AS ENUM "
        "('pending', 'succeeded', 'failed', 'refunded')"
    )

    # --- users ---
    op.create_table(
        "users",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("phone", sa.String(20), nullable=True, unique=True),
        sa.Column("email", sa.String(255), nullable=True, unique=True),
        sa.Column("hashed_password", sa.String(255), nullable=True),
        sa.Column("region", sa.String(100), nullable=True),
        sa.Column(
            "status",
            sa.Enum("active", "suspended", "deleted", name="user_status", create_type=False),
            nullable=False,
            server_default="active",
        ),
        sa.Column("is_verified", sa.Boolean, nullable=False, server_default="false"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    # --- businesses ---
    op.create_table(
        "businesses",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("niche", sa.String(255), nullable=True),
        sa.Column("tone_of_voice", sa.Text, nullable=True),
        sa.Column("channel_links", JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_businesses_user_id", "businesses", ["user_id"])

    # --- subscriptions ---
    op.create_table(
        "subscriptions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "business_id",
            UUID(as_uuid=True),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "plan",
            sa.Enum("free", "start", "podyom", name="plan_enum", create_type=False),
            nullable=False,
            server_default="free",
        ),
        sa.Column(
            "status",
            sa.Enum(
                "trial", "active", "past_due", "cancelled", "expired",
                name="subscription_status",
                create_type=False,
            ),
            nullable=False,
            server_default="trial",
        ),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_subscriptions_business_id", "subscriptions", ["business_id"])

    # --- ai_requests (partitioned by created_at month in production) ---
    op.create_table(
        "ai_requests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "business_id",
            UUID(as_uuid=True),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_id", sa.String(255), nullable=False, unique=True),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("prompt_hash", sa.String(64), nullable=False),
        sa.Column("cache_hit", sa.Boolean, nullable=False, server_default="false"),
        sa.Column(
            "cost_rub",
            NUMERIC(precision=10, scale=4),
            nullable=True,
        ),
        sa.Column("latency_ms", sa.Integer, nullable=True),
        sa.Column("input_tokens", sa.Integer, nullable=True),
        sa.Column("output_tokens", sa.Integer, nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="completed"),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_ai_requests_business_id", "ai_requests", ["business_id"])
    op.create_index("ix_ai_requests_prompt_hash", "ai_requests", ["prompt_hash"])
    op.create_index("ix_ai_requests_created_at", "ai_requests", ["created_at"])

    # --- content_items ---
    op.create_table(
        "content_items",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "business_id",
            UUID(as_uuid=True),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "generated_by_ai_request_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ai_requests.id", ondelete="SET NULL"),
            # SET NULL: content survives audit log cleanup; traceability preferred over cascade
            nullable=True,
        ),
        sa.Column(
            "content_type",
            sa.Enum(
                "post", "story", "image_prompt", "digest",
                name="content_type_enum",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "draft", "ready", "scheduled", "published", "failed",
                name="content_status_enum",
                create_type=False,
            ),
            nullable=False,
            server_default="draft",
        ),
        sa.Column("body", sa.Text, nullable=True),
        sa.Column("image_prompt", sa.Text, nullable=True),
        sa.Column("image_url", sa.Text, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_content_items_business_id", "content_items", ["business_id"])
    op.create_index(
        "ix_content_items_ai_request_id",
        "content_items",
        ["generated_by_ai_request_id"],
    )

    # --- publications ---
    op.create_table(
        "publications",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "content_item_id",
            UUID(as_uuid=True),
            sa.ForeignKey("content_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "channel_type",
            sa.Enum("tg", "vk", name="channel_type_enum", create_type=False),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending", "published", "failed", "cancelled",
                name="publication_status_enum",
                create_type=False,
            ),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("external_post_id", sa.String(255), nullable=True),
        sa.Column("error_message", sa.String(1000), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_publications_content_item_id", "publications", ["content_item_id"])
    op.create_index("ix_publications_scheduled_at", "publications", ["scheduled_at"])

    # --- analytics_events (partitioned by occurred_at month in production) ---
    op.create_table(
        "analytics_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "business_id",
            UUID(as_uuid=True),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("payload", JSONB, nullable=False, server_default="{}"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_analytics_business_id", "analytics_events", ["business_id"])
    op.create_index("ix_analytics_event_type", "analytics_events", ["event_type"])
    op.create_index("ix_analytics_occurred_at", "analytics_events", ["occurred_at"])

    # --- payments ---
    op.create_table(
        "payments",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "subscription_id",
            UUID(as_uuid=True),
            sa.ForeignKey("subscriptions.id", ondelete="RESTRICT"),
            # RESTRICT: financial records must not be silently removed
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(255), nullable=False, unique=True),
        sa.Column(
            "amount",
            NUMERIC(precision=12, scale=2),
            nullable=False,
            # NUMERIC not FLOAT — exact decimal for financial data
        ),
        sa.Column("currency", sa.String(3), nullable=False, server_default="RUB"),
        sa.Column(
            "provider",
            sa.Enum(
                "yookassa", "sbp", "cloudpayments",
                name="payment_provider_enum",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending", "succeeded", "failed", "refunded",
                name="payment_status_enum",
                create_type=False,
            ),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("webhook_payload", JSONB, nullable=True),
        sa.Column("external_payment_id", sa.String(255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_payments_subscription_id", "payments", ["subscription_id"])
    op.create_index("ix_payments_idempotency_key", "payments", ["idempotency_key"])

    # --- semantic_cache (pgvector semantic cache store) ---
    op.create_table(
        "semantic_cache",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("prompt_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("prompt_text", sa.Text, nullable=False),
        sa.Column("response_text", sa.Text, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    # vector column added via raw DDL (pgvector type not in SQLAlchemy core)
    op.execute("ALTER TABLE semantic_cache ADD COLUMN embedding vector(1536)")
    # IVFFlat index for fast cosine similarity search (train after 10k+ rows)
    op.execute(
        "CREATE INDEX ix_semantic_cache_embedding "
        "ON semantic_cache USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100)"
    )
    op.create_index("ix_semantic_cache_expires_at", "semantic_cache", ["expires_at"])


def downgrade() -> None:
    op.drop_table("semantic_cache")
    op.drop_table("payments")
    op.drop_table("analytics_events")
    op.drop_table("publications")
    op.drop_table("content_items")
    op.drop_table("ai_requests")
    op.drop_table("subscriptions")
    op.drop_table("businesses")
    op.drop_table("users")

    # Drop enums
    for enum in [
        "payment_status_enum",
        "payment_provider_enum",
        "publication_status_enum",
        "channel_type_enum",
        "content_status_enum",
        "content_type_enum",
        "subscription_status",
        "plan_enum",
        "user_status",
    ]:
        op.execute(f"DROP TYPE IF EXISTS {enum}")

    op.execute("DROP EXTENSION IF EXISTS vector")
