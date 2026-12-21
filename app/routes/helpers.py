"""Shared route utilities. Does NOT import main_bp (avoids circular imports)."""
import re

from flask import abort
from flask_login import current_user

from app import plan_service
from app.models import Appliance, FeatureRequest, FrequencyUnit, PaintColor, Room, Vendor, VendorQuote, Zone

_HEX_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')


def slugify(text):
    return re.sub(r'[^a-z0-9]+', '_', text.strip().lower()).strip('_')


def safe_next_path(target):
    """Return target if it's a same-site path, else None — keeps the post-login redirect on this site."""
    if not target or not target.startswith('/') or target.startswith('//'):
        return None
    # Browsers treat a backslash as '/' and silently drop tabs/newlines, so
    # either could turn this into a '//other-host' redirect.
    if '\\' in target or any(ord(char) < 32 for char in target):
        return None
    return target


def _bad_request(msg):
    return {'error': msg}, 400


def _not_found(resource):
    return {'error': f'{resource} not found'}, 404


def get_household_appliance_or_404(appliance_id):
    """Fetch an appliance scoped to the current user's household, or 404."""
    appliance = Appliance.query.filter_by(
        id=appliance_id, household_id=current_user.household_id
    ).first()
    if appliance is None:
        abort(404)
    return appliance


def get_household_vendor_or_404(vendor_id):
    """Fetch a vendor scoped to the current user's household, or 404."""
    vendor = Vendor.query.filter_by(
        id=vendor_id, household_id=current_user.household_id
    ).first()
    if vendor is None:
        abort(404)
    return vendor


def get_vendor_quote_or_404(vendor, quote_id):
    """Fetch a quote belonging to `vendor` (already household-scoped), or 404."""
    quote = VendorQuote.query.filter_by(id=quote_id, vendor_id=vendor.id).first()
    if quote is None:
        abort(404)
    return quote


def get_household_quote_or_404(quote_id):
    """Fetch a quote scoped (through its vendor) to the current user's household, or 404."""
    quote = VendorQuote.query.join(Vendor).filter(
        VendorQuote.id == quote_id, Vendor.household_id == current_user.household_id
    ).first()
    if quote is None:
        abort(404)
    return quote


def get_household_paint_color_or_404(paint_color_id):
    """Fetch a paint color scoped to the current user's household, or 404."""
    paint_color = PaintColor.query.filter_by(
        id=paint_color_id, household_id=current_user.household_id
    ).first()
    if paint_color is None:
        abort(404)
    return paint_color


def get_household_room_or_404(room_id):
    """Fetch a room scoped to the current user's household, or 404."""
    room = Room.query.filter_by(
        id=room_id, household_id=current_user.household_id
    ).first()
    if room is None:
        abort(404)
    return room


def get_household_zone_or_404(zone_id):
    """Fetch a zone scoped to the current user's household, or 404."""
    zone = Zone.query.filter_by(
        id=zone_id, household_id=current_user.household_id
    ).first()
    if zone is None:
        abort(404)
    return zone


def get_household_plan_or_404(plan_id):
    """Fetch a plan scoped to the current user's household, or 404."""
    plan = plan_service.find_plan(current_user.household_id, plan_id)
    if plan is None:
        abort(404)
    return plan


def get_plan_item_or_404(items, item_id):
    """Fetch one of a plan's own requirements/options/decisions (already household-scoped), or 404."""
    item = next((item for item in items if item.id == item_id), None)
    if item is None:
        abort(404)
    return item


def get_household_feature_request_or_404(feature_request_id):
    """Fetch a feature request scoped to the current user's household, or 404."""
    feature_request = FeatureRequest.query.filter_by(
        id=feature_request_id, household_id=current_user.household_id
    ).first()
    if feature_request is None:
        abort(404)
    return feature_request


def parse_service_target(value, household_id):
    """Parse a service-record form's 'appliance:<id>' / 'zone:<id>' target select
    into (appliance, zone) — both None if blank, malformed, or the referenced row
    isn't in this household."""
    value = (value or '').strip()
    if not value:
        return None, None
    kind, _, raw_id = value.partition(':')
    try:
        target_id = int(raw_id)
    except ValueError:
        return None, None
    if kind == 'appliance':
        return Appliance.query.filter_by(id=target_id, household_id=household_id).first(), None
    if kind == 'zone':
        return None, Zone.query.filter_by(id=target_id, household_id=household_id).first()
    return None, None


def parse_hex_color(value):
    """Validate a '#RRGGBB' color input; returns the uppercased value or None if
    blank/malformed. Validating here means any hex value that reaches a template
    is already safe to drop into a `style="background-color: ..."` attribute."""
    value = (value or '').strip()
    if not value:
        return None
    return value.upper() if _HEX_COLOR_RE.match(value) else None


def parse_date(value):
    """Parse an HTML date input (YYYY-MM-DD) into a date, or None if blank."""
    from datetime import datetime
    if not value:
        return None
    return datetime.strptime(value, '%Y-%m-%d').date()


def parse_decimal(value):
    """Parse a form's cost/price input into a Decimal, or None if blank/invalid."""
    from decimal import Decimal, InvalidOperation
    value = (value or '').strip()
    if not value:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def parse_pro_service_interval(form):
    """Parse an Appliance/Zone edit form's paired interval-value + interval-unit
    fields; both must be present or the interval is treated as unset."""
    value = form.get('pro_service_interval_value', '').strip()
    unit = form.get('pro_service_interval_unit', '').strip()
    if not value or not unit:
        return None, None
    return int(value), FrequencyUnit(unit)


def parse_household_zone_id(form, household_id):
    """The posted zone_id if it names a zone in this household, else None."""
    zone_id = form.get('zone_id', '').strip()
    if not zone_id.isdigit():
        return None
    zone = Zone.query.filter_by(id=int(zone_id), household_id=household_id).first()
    return zone.id if zone else None
