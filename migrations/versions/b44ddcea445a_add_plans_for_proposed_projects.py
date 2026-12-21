"""add plans (proposed projects), their requirements/options/decisions, and document captions

Revision ID: b44ddcea445a
Revises: 31838185e921
Create Date: 2026-12-21 18:07:40.277553

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b44ddcea445a'
down_revision = '31838185e921'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('plans',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('household_id', sa.Integer(), nullable=False),
    sa.Column('parent_id', sa.Integer(), nullable=True),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('summary', sa.String(length=300), nullable=True),
    sa.Column('body', sa.Text(), nullable=True),
    sa.Column('status', sa.Enum('idea', 'scoping', 'quoting', 'ready', 'in_progress', 'done', 'shelved', name='planstatus', native_enum=False), nullable=False),
    sa.Column('priority', sa.Enum('low', 'medium', 'high', 'urgent', name='planpriority', native_enum=False), nullable=False),
    sa.Column('target_date', sa.Date(), nullable=True),
    sa.Column('budget', sa.Numeric(precision=10, scale=2), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['household_id'], ['households.id'], ),
    sa.ForeignKeyConstraint(['parent_id'], ['plans.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('plans', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_plans_household_id'), ['household_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_plans_parent_id'), ['parent_id'], unique=False)

    op.create_table('plan_options',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('price', sa.Numeric(precision=10, scale=2), nullable=True),
    sa.Column('product_url', sa.String(length=1000), nullable=True),
    sa.Column('status', sa.Enum('considering', 'chosen', 'rejected', name='optionstatus', native_enum=False), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('sort_order', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('plan_options', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_plan_options_plan_id'), ['plan_id'], unique=False)

    op.create_table('plan_requirements',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('text', sa.String(length=300), nullable=False),
    sa.Column('category', sa.Enum('aesthetic', 'technical', 'functional', 'other', name='requirementcategory', native_enum=False), nullable=False),
    sa.Column('importance', sa.Enum('must', 'nice', name='requirementimportance', native_enum=False), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('sort_order', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('plan_requirements', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_plan_requirements_plan_id'), ['plan_id'], unique=False)

    op.create_table('plan_rooms',
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('room_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('plan_id', 'room_id')
    )
    op.create_table('plan_vendors',
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('vendor_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['vendor_id'], ['vendors.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('plan_id', 'vendor_id')
    )
    op.create_table('plan_zones',
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('zone_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['zone_id'], ['zones.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('plan_id', 'zone_id')
    )
    op.create_table('plan_appliances',
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('appliance_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['appliance_id'], ['appliances.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('plan_id', 'appliance_id')
    )
    op.create_table('plan_decisions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('option_id', sa.Integer(), nullable=True),
    sa.Column('decided_on', sa.Date(), nullable=False),
    sa.Column('summary', sa.String(length=300), nullable=False),
    sa.Column('rationale', sa.Text(), nullable=True),
    sa.Column('decided_by', sa.String(length=120), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['option_id'], ['plan_options.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('plan_decisions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_plan_decisions_plan_id'), ['plan_id'], unique=False)

    op.create_table('plan_paint_colors',
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('paint_color_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['paint_color_id'], ['paint_colors.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('plan_id', 'paint_color_id')
    )
    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.add_column(sa.Column('caption', sa.String(length=300), nullable=True))

    with op.batch_alter_table('vendor_quotes', schema=None) as batch_op:
        batch_op.add_column(sa.Column('plan_id', sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f('ix_vendor_quotes_plan_id'), ['plan_id'], unique=False)
        batch_op.create_foreign_key('fk_vendor_quotes_plan_id_plans', 'plans', ['plan_id'], ['id'])



def downgrade():
    with op.batch_alter_table('vendor_quotes', schema=None) as batch_op:
        batch_op.drop_constraint('fk_vendor_quotes_plan_id_plans', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_vendor_quotes_plan_id'))
        batch_op.drop_column('plan_id')

    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.drop_column('caption')

    op.drop_table('plan_paint_colors')
    with op.batch_alter_table('plan_decisions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_plan_decisions_plan_id'))

    op.drop_table('plan_decisions')
    op.drop_table('plan_appliances')
    op.drop_table('plan_zones')
    op.drop_table('plan_vendors')
    op.drop_table('plan_rooms')
    with op.batch_alter_table('plan_requirements', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_plan_requirements_plan_id'))

    op.drop_table('plan_requirements')
    with op.batch_alter_table('plan_options', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_plan_options_plan_id'))

    op.drop_table('plan_options')
    with op.batch_alter_table('plans', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_plans_parent_id'))
        batch_op.drop_index(batch_op.f('ix_plans_household_id'))

    op.drop_table('plans')
