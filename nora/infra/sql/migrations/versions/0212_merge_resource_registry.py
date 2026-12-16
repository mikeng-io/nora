"""Join the published Cognitive Graph and resource registry migration chains."""

revision = "0212_merge_resource_registry"
down_revision = ("0211_retire_participation", "0164_resource_registry")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
