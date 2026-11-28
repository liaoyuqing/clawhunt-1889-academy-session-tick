"""academy course/session/enrollment/checkin/outbox tables.

Revision ID: 0001_academy
Revises:
Create Date: 2026-06-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_academy"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'academy_course',
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('org_id', sa.String(36), nullable=False),
        sa.Column('site_id', sa.String(36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(64)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_academy_course_status', 'academy_course', ['status'])
    op.create_index('ix_academy_course_org_id', 'academy_course', ['org_id'])
    op.create_index('ix_academy_course_site_id', 'academy_course', ['site_id'])
    op.create_index('ix_academy_course_deleted_at', 'academy_course', ['deleted_at'])

    op.create_table(
        'academy_session',
        sa.Column('course_id', sa.String(36), sa.ForeignKey('academy_course.id'), nullable=False),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('signup_open_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('signup_close_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('end_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('capacity', sa.Integer(), nullable=False),
        sa.Column('waitlist_capacity', sa.Integer(), nullable=False),
        sa.Column('enrolled_count', sa.Integer(), nullable=False),
        sa.Column('waitlist_count', sa.Integer(), nullable=False),
        sa.Column('row_version', sa.Integer(), nullable=False),
        sa.Column('status_changed_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('org_id', sa.String(36), nullable=False),
        sa.Column('site_id', sa.String(36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(64)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint('waitlist_capacity >= 0', name='ck_session_waitlist_capacity_non_negative'),
        sa.CheckConstraint('capacity >= 0', name='ck_session_capacity_non_negative'),
    )
    op.create_index('ix_session_status_signup_open_at', 'academy_session', ['status', 'signup_open_at'])
    op.create_index('ix_session_status_end_at', 'academy_session', ['status', 'end_at'])
    op.create_index('ix_academy_session_course_id', 'academy_session', ['course_id'])
    op.create_index('ix_academy_session_site_id', 'academy_session', ['site_id'])
    op.create_index('ix_academy_session_status', 'academy_session', ['status'])
    op.create_index('ix_academy_session_org_id', 'academy_session', ['org_id'])
    op.create_index('ix_academy_session_deleted_at', 'academy_session', ['deleted_at'])

    op.create_table(
        'academy_enrollment',
        sa.Column('session_id', sa.String(36), sa.ForeignKey('academy_session.id'), nullable=False),
        sa.Column('member_ref', sa.String(64), nullable=False),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('absence_marked_at', sa.DateTime(timezone=True)),
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('org_id', sa.String(36), nullable=False),
        sa.Column('site_id', sa.String(36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(64)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('session_id', 'member_ref', name='uq_enrollment_session_member'),
    )
    op.create_index('ix_academy_enrollment_status', 'academy_enrollment', ['status'])
    op.create_index('ix_academy_enrollment_deleted_at', 'academy_enrollment', ['deleted_at'])
    op.create_index('ix_enrollment_session_status', 'academy_enrollment', ['session_id', 'status'])
    op.create_index('ix_academy_enrollment_site_id', 'academy_enrollment', ['site_id'])
    op.create_index('ix_academy_enrollment_org_id', 'academy_enrollment', ['org_id'])
    op.create_index('ix_academy_enrollment_session_id', 'academy_enrollment', ['session_id'])

    op.create_table(
        'academy_checkin_module',
        sa.Column('session_id', sa.String(36), sa.ForeignKey('academy_session.id'), nullable=False),
        sa.Column('module_key', sa.String(64), nullable=False),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('org_id', sa.String(36), nullable=False),
        sa.Column('site_id', sa.String(36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(64)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('session_id', 'module_key', name='uq_module_session_key'),
    )
    op.create_index('ix_academy_checkin_module_session_id', 'academy_checkin_module', ['session_id'])
    op.create_index('ix_academy_checkin_module_deleted_at', 'academy_checkin_module', ['deleted_at'])
    op.create_index('ix_academy_checkin_module_site_id', 'academy_checkin_module', ['site_id'])
    op.create_index('ix_academy_checkin_module_org_id', 'academy_checkin_module', ['org_id'])

    op.create_table(
        'academy_checkin',
        sa.Column('session_id', sa.String(36), sa.ForeignKey('academy_session.id'), nullable=False),
        sa.Column('enrollment_id', sa.String(36), sa.ForeignKey('academy_enrollment.id'), nullable=False),
        sa.Column('module_id', sa.String(36), sa.ForeignKey('academy_checkin_module.id'), nullable=False),
        sa.Column('checked_in_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('method', sa.String(32), nullable=False),
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('org_id', sa.String(36), nullable=False),
        sa.Column('site_id', sa.String(36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(64)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_academy_checkin_deleted_at', 'academy_checkin', ['deleted_at'])
    op.create_index('ix_academy_checkin_site_id', 'academy_checkin', ['site_id'])
    op.create_index('ix_academy_checkin_enrollment_id', 'academy_checkin', ['enrollment_id'])
    op.create_index('ix_checkin_enrollment_module', 'academy_checkin', ['enrollment_id', 'module_id'])
    op.create_index('ix_academy_checkin_session_id', 'academy_checkin', ['session_id'])
    op.create_index('ix_academy_checkin_org_id', 'academy_checkin', ['org_id'])

    op.create_table(
        'academy_session_transition',
        sa.Column('session_id', sa.String(36), sa.ForeignKey('academy_session.id'), nullable=False),
        sa.Column('from_status', sa.String(24), nullable=False),
        sa.Column('to_status', sa.String(24), nullable=False),
        sa.Column('reason', sa.String(64), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('tick_id', sa.String(64), nullable=False),
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('org_id', sa.String(36), nullable=False),
        sa.Column('site_id', sa.String(36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(64)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('session_id', 'from_status', 'to_status', name='uq_transition_session_edge'),
    )
    op.create_index('ix_academy_session_transition_tick_id', 'academy_session_transition', ['tick_id'])
    op.create_index('ix_academy_session_transition_org_id', 'academy_session_transition', ['org_id'])
    op.create_index('ix_academy_session_transition_session_id', 'academy_session_transition', ['session_id'])
    op.create_index('ix_academy_session_transition_site_id', 'academy_session_transition', ['site_id'])
    op.create_index('ix_academy_session_transition_deleted_at', 'academy_session_transition', ['deleted_at'])

    op.create_table(
        'academy_notification_outbox',
        sa.Column('session_id', sa.String(36), nullable=False),
        sa.Column('event', sa.String(64), nullable=False),
        sa.Column('payload_json', sa.String(2000), nullable=False),
        sa.Column('delivered_at', sa.DateTime(timezone=True)),
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('org_id', sa.String(36), nullable=False),
        sa.Column('site_id', sa.String(36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(64)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_academy_notification_outbox_session_id', 'academy_notification_outbox', ['session_id'])
    op.create_index('ix_academy_notification_outbox_deleted_at', 'academy_notification_outbox', ['deleted_at'])
    op.create_index('ix_academy_notification_outbox_org_id', 'academy_notification_outbox', ['org_id'])
    op.create_index('ix_academy_notification_outbox_site_id', 'academy_notification_outbox', ['site_id'])


def downgrade() -> None:
    op.drop_table('academy_notification_outbox')
    op.drop_table('academy_session_transition')
    op.drop_table('academy_checkin')
    op.drop_table('academy_checkin_module')
    op.drop_table('academy_enrollment')
    op.drop_table('academy_session')
    op.drop_table('academy_course')
