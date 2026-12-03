"""Household-scoped key/value settings, backed by the AppSetting table.

The single place that reads/writes AppSetting rows, mirroring how
document_service owns Document/DocumentLink. Values are opaque strings; callers
serialize structured data (e.g. JSON) themselves.
"""
from app import db
from app.models import AppSetting


def get(household_id, key, default=None):
    row = AppSetting.query.filter_by(household_id=household_id, key=key).first()
    return row.value if row is not None else default


def set(household_id, key, value):
    """Upsert a setting. Does not commit — the caller owns the transaction."""
    row = AppSetting.query.filter_by(household_id=household_id, key=key).first()
    if row is None:
        row = AppSetting(household_id=household_id, key=key)
        db.session.add(row)
    row.value = value
    return row


def delete(household_id, key):
    """Remove a setting if present. Does not commit."""
    AppSetting.query.filter_by(household_id=household_id, key=key).delete()
