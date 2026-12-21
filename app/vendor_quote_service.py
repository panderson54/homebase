"""Create/update/link/accept/delete vendor quotes. The one rule beyond plain
CRUD: a job (the Appliance or Zone a quote is linked to) has at most one
accepted quote, so accepting one declines that job's other competing bids,
whichever vendor they came from. An unlinked quote has no competitors to
decline, and an independent estimate (separate work) is never a rival."""
from datetime import date

from app import db, document_service, plan_service
from app.models import QuoteStatus, Vendor, VendorQuote


class QuoteValidationError(ValueError):
    pass


def _clean(quote_number, description, amount, valid_until, status, quoted_on, is_independent_estimate):
    quote_number = (quote_number or '').strip() or None
    if quote_number is None and amount is None:
        raise QuoteValidationError('Enter a quote number or an amount.')
    if amount is not None and amount < 0:
        raise QuoteValidationError('Amount cannot be negative.')
    try:
        status = QuoteStatus(status or QuoteStatus.pending.value)
    except ValueError:
        raise QuoteValidationError('Status must be pending, accepted, or declined.') from None
    return {
        'quote_number': quote_number,
        'description': (description or '').strip() or None,
        'amount': amount,
        'quoted_on': quoted_on,
        'valid_until': valid_until,
        'status': status,
        'is_independent_estimate': bool(is_independent_estimate),
    }


_UNCHANGED = object()


def _validate_plan(vendor, plan):
    if plan is not None and plan is not _UNCHANGED and plan.household_id != vendor.household_id:
        raise QuoteValidationError('That plan is not in this household.')


def _validate_job(vendor, appliance, zone):
    if appliance is not None and zone is not None:
        raise QuoteValidationError('Link the quote to an appliance or a zone, not both.')
    job = appliance or zone
    if job is not None and job.household_id != vendor.household_id:
        raise QuoteValidationError('That item is not in this household.')


def _decline_competitors(quote):
    if quote.job is None or quote.is_independent_estimate:
        return
    for other in quote.job.quotes:
        if other is not quote and not other.is_independent_estimate:
            other.status = QuoteStatus.declined


def _on_accepted(quote):
    if quote.accepted_on is None:
        quote.accepted_on = date.today()
    _decline_competitors(quote)
    plan_service.sync_status_from_quote(quote)


def create(vendor, quote_number=None, description=None, amount=None, valid_until=None, status=None,
           appliance=None, zone=None, quoted_on=None, is_independent_estimate=False, plan=None):
    """Raises QuoteValidationError if the fields don't describe a usable quote."""
    fields = _clean(quote_number, description, amount, valid_until, status, quoted_on, is_independent_estimate)
    _validate_job(vendor, appliance, zone)
    _validate_plan(vendor, plan)
    quote = VendorQuote(vendor=vendor, appliance=appliance, zone=zone, plan=plan, **fields)
    db.session.add(quote)
    db.session.flush()
    if quote.status == QuoteStatus.accepted:
        _on_accepted(quote)
    db.session.commit()
    return quote


def update(quote, quote_number=None, description=None, amount=None, valid_until=None, status=None,
           appliance=None, zone=None, quoted_on=None, is_independent_estimate=False, plan=_UNCHANGED):
    """plan moves the quote to that plan (None detaches it); omitted, it stays put.
    Raises QuoteValidationError if the fields don't describe a usable quote."""
    fields = _clean(quote_number, description, amount, valid_until, status, quoted_on, is_independent_estimate)
    _validate_job(quote.vendor, appliance, zone)
    _validate_plan(quote.vendor, plan)
    for name, value in {**fields, 'appliance': appliance, 'zone': zone}.items():
        setattr(quote, name, value)
    # Before _on_accepted, so accepting while moving the quote advances the new plan, not the old one.
    if plan is not _UNCHANGED:
        quote.plan = plan
    if quote.status == QuoteStatus.accepted:
        _on_accepted(quote)
    db.session.commit()
    return quote


def sorted_by_quoted_on(quotes):
    """Newest quote date first; quotes with no date last."""
    dated = sorted((q for q in quotes if q.quoted_on), key=lambda q: q.quoted_on, reverse=True)
    return dated + [q for q in quotes if not q.quoted_on]


def link(quote, appliance=None, zone=None):
    """Raises QuoteValidationError for a missing, doubled, or foreign job."""
    if appliance is None and zone is None:
        raise QuoteValidationError('Choose an item to link the quote to.')
    _validate_job(quote.vendor, appliance, zone)
    quote.appliance = appliance
    quote.zone = zone
    # An already-accepted quote arriving on a job becomes that job's one winner.
    if quote.status == QuoteStatus.accepted:
        _decline_competitors(quote)
    db.session.commit()
    return quote


def unlink(quote):
    quote.appliance = None
    quote.zone = None
    db.session.commit()
    return quote


def accept(quote):
    quote.status = QuoteStatus.accepted
    _on_accepted(quote)
    db.session.commit()
    return quote


def delete(quote):
    # Documents are a polymorphic link, not a DB-enforced cascade.
    for document in document_service.get_documents_for('vendor_quote', quote.id):
        document_service.unlink_and_maybe_delete(document.id, 'vendor_quote', quote.id)
    db.session.delete(quote)
    db.session.commit()


def _household_quotes(household_id):
    return VendorQuote.query.join(Vendor).filter(Vendor.household_id == household_id)


def household_quotes(household_id, vendor_id=None, without_plan=False):
    """Newest first. without_plan: only quotes not yet attached to a plan."""
    query = _household_quotes(household_id)
    if vendor_id:
        query = query.filter(VendorQuote.vendor_id == vendor_id)
    if without_plan:
        query = query.filter(VendorQuote.plan_id.is_(None))
    return query.order_by(VendorQuote.created_at.desc(), VendorQuote.id.desc()).all()


def unlinked_quotes(household_id):
    return _household_quotes(household_id).filter(
        VendorQuote.appliance_id.is_(None), VendorQuote.zone_id.is_(None),
    ).order_by(Vendor.name, VendorQuote.created_at.desc()).all()


def open_quotes_by_job(household_id):
    """Pending quotes grouped by job as [{'appliance', 'zone', 'independent', 'quotes'}], jobs
    sorted by name with the unlinked group (both None) last. A job's independent
    estimates form their own group, after its competing bids."""
    quotes = _household_quotes(household_id).filter(
        VendorQuote.status == QuoteStatus.pending,
    ).order_by(VendorQuote.created_at).all()
    groups = {}
    for quote in quotes:
        key = (quote.appliance, quote.zone, quote.is_independent_estimate)
        groups.setdefault(key, []).append(quote)
    return sorted(
        (
            {'appliance': appliance, 'zone': zone, 'independent': independent, 'quotes': group}
            for (appliance, zone, independent), group in groups.items()
        ),
        key=_group_sort_key,
    )


def _group_sort_key(group):
    job = group['appliance'] or group['zone']
    return (job is None, job.name.lower() if job else '', group['independent'])
