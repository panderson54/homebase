"""Create, update, link and delete Plans (proposed projects) and their requirements,
options and decisions. Shared by the web routes and the MCP tools, so every linked id
is checked against the plan's household here rather than by each caller.

Fields are passed through the same cleaners on create and update, and accept either
Python values or the strings a form or an agent sends ('2027-03-01', '1500.00')."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from app import db, document_service
from app.models import (
    Appliance, DocumentType, OptionStatus, PaintColor, Plan, PlanDecision, PlanOption, PlanPriority,
    PlanRequirement, PlanStatus, QuoteStatus, RequirementCategory, RequirementImportance, Room, Vendor,
    VendorQuote, Zone,
)

MAX_MONEY = Decimal('99999999.99')  # Numeric(10, 2)

# entity_type -> (model, Plan relationship, label for errors). Quotes link differently
# (a FK on the quote, see link()), so they aren't in this table.
LINKABLE = {
    'room': (Room, 'rooms', 'room'),
    'zone': (Zone, 'zones', 'zone'),
    'appliance': (Appliance, 'appliances', 'appliance'),
    'paint_color': (PaintColor, 'paint_colors', 'paint color'),
    'vendor': (Vendor, 'vendors', 'vendor'),
}
LINK_TYPES = (*LINKABLE, 'quote')

# Statuses a quote's lifecycle can push a plan forward through; Shelved sits outside it.
STATUS_PROGRESSION = (
    PlanStatus.idea, PlanStatus.scoping, PlanStatus.quoting,
    PlanStatus.ready, PlanStatus.in_progress, PlanStatus.done,
)

PRIORITY_RANK = {PlanPriority.urgent: 0, PlanPriority.high: 1, PlanPriority.medium: 2, PlanPriority.low: 3}


class PlanError(ValueError):
    pass


def _text(field, max_length=None, required=False):
    def clean(value):
        value = (value or '').strip() or None
        if value is None and required:
            raise PlanError(f'{field} is required.')
        if value is not None and max_length and len(value) > max_length:
            raise PlanError(f'{field} must be {max_length} characters or fewer.')
        return value
    return clean


def _choice(enum_cls, field):
    def clean(value):
        if isinstance(value, enum_cls):
            return value
        try:
            return enum_cls(value)
        except ValueError:
            raise PlanError(f'{field} must be one of: {", ".join(m.value for m in enum_cls)}.') from None
    return clean


def _date(field):
    def clean(value):
        if value in (None, ''):
            return None
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise PlanError(f'{field} must be a date in YYYY-MM-DD format.') from None
    return clean


def _money(field):
    def clean(value):
        if value in (None, ''):
            return None
        try:
            amount = Decimal(str(value).replace(',', '').lstrip('$')).quantize(Decimal('0.01'))
        except InvalidOperation:
            raise PlanError(f'{field} must be a number.') from None
        if not amount.is_finite() or amount < 0 or amount > MAX_MONEY:
            raise PlanError(f'{field} must be between 0 and {MAX_MONEY:,}.')
        return amount
    return clean


def _url(field):
    text = _text(field, max_length=1000)

    def clean(value):
        value = text(value)
        if value is None:
            return None
        # Only web links: these are rendered as hrefs, so javascript: and data: URLs are out.
        parsed = urlparse(value)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise PlanError(f'{field} must be an http(s) link.')
        return value
    return clean


def _int(field):
    def clean(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            raise PlanError(f'{field} must be a whole number.') from None
    return clean


def _apply(obj, fields, cleaners):
    """Clean and set each given field; raises PlanError (setting nothing) on any bad one."""
    unknown = set(fields) - set(cleaners)
    if unknown:
        raise PlanError(f'Unknown field(s): {", ".join(sorted(unknown))}.')
    cleaned = {name: cleaners[name](value) for name, value in fields.items()}
    for name, value in cleaned.items():
        setattr(obj, name, value)


PLAN_FIELDS = {
    'title': _text('Title', 200, required=True),
    'summary': _text('Summary', 300),
    'body': _text('Body'),
    'status': _choice(PlanStatus, 'Status'),
    'priority': _choice(PlanPriority, 'Priority'),
    'target_date': _date('Target date'),
    'budget': _money('Budget'),
}
REQUIREMENT_FIELDS = {
    'text': _text('Requirement', 300, required=True),
    'category': _choice(RequirementCategory, 'Category'),
    'importance': _choice(RequirementImportance, 'Importance'),
    'notes': _text('Notes'),
    'sort_order': _int('Sort order'),
}
OPTION_FIELDS = {
    'name': _text('Name', 200, required=True),
    'description': _text('Description'),
    'price': _money('Price'),
    'product_url': _url('Product link'),
    'notes': _text('Notes'),
    'sort_order': _int('Sort order'),
}
DECISION_FIELDS = {
    'summary': _text('Decision', 300, required=True),
    'rationale': _text('Rationale'),
    'decided_by': _text('Decided by', 120, required=True),
    'decided_on': _date('Decision date'),
}


def list_plans(household_id, status=None, priority=None, room_id=None, appliance_id=None, zone_id=None,
               parent_id=None):
    """Plans matching every given filter, most urgent first, then soonest target date."""
    query = Plan.query.filter_by(household_id=household_id)
    if status:
        query = query.filter(Plan.status == _choice(PlanStatus, 'Status')(status))
    if priority:
        query = query.filter(Plan.priority == _choice(PlanPriority, 'Priority')(priority))
    if room_id:
        query = query.filter(Plan.rooms.any(Room.id == room_id))
    if appliance_id:
        query = query.filter(Plan.appliances.any(Appliance.id == appliance_id))
    if zone_id:
        query = query.filter(Plan.zones.any(Zone.id == zone_id))
    if parent_id:
        query = query.filter(Plan.parent_id == parent_id)
    return sorted(query.all(), key=lambda p: (
        PRIORITY_RANK[p.priority], p.target_date is None, p.target_date or date.max, p.title.lower(),
    ))


def create_plan(household_id, title, parent_id=None, links=None, **fields):
    """links: {entity_type: [ids]} for any of LINK_TYPES. Raises PlanError for bad
    input or an id outside the household; nothing is saved in that case."""
    plan = Plan(household_id=household_id, status=PlanStatus.idea, priority=PlanPriority.medium)
    _apply(plan, {'title': title, **fields}, PLAN_FIELDS)
    parent = _valid_parent(plan, parent_id) if parent_id else None
    targets = [(entity_type, _resolve(household_id, entity_type, entity_id))
               for entity_type, ids in (links or {}).items() for entity_id in ids]
    for entity_type, target in targets:
        if entity_type == 'quote':
            _check_quote_free(target, plan)
    # Only now attach anything: assigning a parent or link cascades the plan into the session.
    db.session.add(plan)
    plan.parent = parent
    for entity_type, target in targets:
        _link(plan, entity_type, target)
    db.session.commit()
    return plan


def update_plan(plan, parent_id=..., body_append=None, links=None, **fields):
    """Set only the fields given. parent_id=None detaches from the parent; body_append
    adds a paragraph to the body without resending it; links ({entity_type: [ids]}, not
    quotes) replaces each given type's links. Raises PlanError on bad input, changing nothing."""
    if body_append and body_append.strip():
        current = fields.get('body', plan.body)
        fields['body'] = f'{current.rstrip()}\n\n{body_append.strip()}' if current else body_append
    if parent_id is not ...:
        parent = _valid_parent(plan, parent_id) if parent_id else None
    replacements = {}
    for entity_type, ids in (links or {}).items():
        if entity_type not in LINKABLE:
            raise PlanError(f'Only {", ".join(LINKABLE)} links can be replaced in bulk.')
        replacements[entity_type] = [_resolve(plan.household_id, entity_type, entity_id) for entity_id in ids]
    _apply(plan, fields, PLAN_FIELDS)
    if parent_id is not ...:
        plan.parent = parent
    for entity_type, targets in replacements.items():
        setattr(plan, LINKABLE[entity_type][1], targets)
    _touch(plan)
    db.session.commit()
    return plan


def _touch(plan):
    # updated_at's onupdate only fires when the plans row itself changes; a new
    # requirement, option or attachment should still count as activity on the plan.
    plan.updated_at = datetime.utcnow()


def delete_plan(plan):
    """Deletes its requirements, options, decisions and attachments; its sub-plans,
    quotes and the things it links to are kept, just detached."""
    for option in plan.options:
        _delete_documents('plan_option', option.id)
    _delete_documents('plan', plan.id)
    db.session.delete(plan)
    db.session.commit()


def _delete_documents(entity_type, entity_id):
    # Documents are a polymorphic link, not a DB-enforced cascade.
    for document in document_service.get_documents_for(entity_type, entity_id):
        document_service.unlink_and_maybe_delete(document.id, entity_type, entity_id)


def _valid_parent(plan, parent_id):
    parent = Plan.query.filter_by(id=parent_id, household_id=plan.household_id).first()
    if parent is None:
        raise PlanError(f'No plan {parent_id} in this household.')
    ancestor = parent
    while ancestor is not None:
        if ancestor is plan:
            raise PlanError('A plan cannot be nested under itself or one of its own sub-plans.')
        ancestor = ancestor.parent
    return parent


def _resolve(household_id, entity_type, entity_id):
    if entity_type == 'quote':
        target = VendorQuote.query.join(Vendor).filter(
            VendorQuote.id == entity_id, Vendor.household_id == household_id,
        ).first()
        label = 'quote'
    elif entity_type in LINKABLE:
        model, _, label = LINKABLE[entity_type]
        target = model.query.filter_by(id=entity_id, household_id=household_id).first()
    else:
        raise PlanError(f'Link type must be one of: {", ".join(LINK_TYPES)}.')
    if target is None:
        raise PlanError(f'No {label} {entity_id} in this household.')
    return target


def _check_quote_free(quote, plan):
    if quote.plan is not None and quote.plan is not plan:
        raise PlanError(f'Quote {quote.id} already belongs to plan {quote.plan_id}; unlink it there first.')


def _link(plan, entity_type, target):
    if entity_type == 'quote':
        _check_quote_free(target, plan)
        target.plan = plan
        sync_status_from_quote(target)
        return
    linked = getattr(plan, LINKABLE[entity_type][1])
    if target not in linked:
        linked.append(target)


def link(plan, entity_type, entity_id):
    """Link a room, zone, appliance, paint color, vendor or quote to the plan (idempotent).
    A quote belongs to at most one plan. Raises PlanError for a bad type or foreign id."""
    _link(plan, entity_type, _resolve(plan.household_id, entity_type, entity_id))
    _touch(plan)
    db.session.commit()
    return plan


def unlink(plan, entity_type, entity_id):
    """Remove a link if present. Raises PlanError for a bad type or foreign id."""
    target = _resolve(plan.household_id, entity_type, entity_id)
    if entity_type == 'quote':
        if target.plan is plan:
            target.plan = None
    else:
        linked = getattr(plan, LINKABLE[entity_type][1])
        if target in linked:
            linked.remove(target)
    _touch(plan)
    db.session.commit()
    return plan


def sync_status_from_quote(quote):
    """Move the quote's plan forward to match the quote: accepted → Ready, started →
    In progress, completed → Done. Never moves a plan backward or out of Shelved.
    Doesn't commit: called from inside the quote and project services' own saves."""
    plan = quote.plan
    if plan is None or plan.status == PlanStatus.shelved or quote.status != QuoteStatus.accepted:
        return
    if quote.completed_on:
        target = PlanStatus.done
    elif quote.started_on:
        target = PlanStatus.in_progress
    else:
        target = PlanStatus.ready
    if STATUS_PROGRESSION.index(target) > STATUS_PROGRESSION.index(plan.status):
        plan.status = target


def _next_sort_order(items):
    return max((item.sort_order for item in items), default=-1) + 1


def add_requirement(plan, text, **fields):
    requirement = PlanRequirement(
        category=RequirementCategory.other, importance=RequirementImportance.must,
        sort_order=_next_sort_order(plan.requirements),
    )
    _apply(requirement, {'text': text, **fields}, REQUIREMENT_FIELDS)
    plan.requirements.append(requirement)
    _touch(plan)
    db.session.commit()
    return requirement


def update_requirement(requirement, **fields):
    _apply(requirement, fields, REQUIREMENT_FIELDS)
    _touch(requirement.plan)
    db.session.commit()
    return requirement


def delete_requirement(requirement):
    _touch(requirement.plan)
    db.session.delete(requirement)
    db.session.commit()


_option_status = _choice(OptionStatus, 'Option status')


def _set_option_status(option, status):
    # One chosen option per plan; the previous pick goes back to Considering, not Rejected,
    # so changing your mind loses nothing.
    if status == OptionStatus.chosen:
        for other in option.plan.options:
            if other is not option and other.status == OptionStatus.chosen:
                other.status = OptionStatus.considering
    option.status = status


def add_option(plan, name, status=None, **fields):
    status = _option_status(status or OptionStatus.considering)
    option = PlanOption(sort_order=_next_sort_order(plan.options))
    _apply(option, {'name': name, **fields}, OPTION_FIELDS)
    plan.options.append(option)
    _set_option_status(option, status)
    _touch(plan)
    db.session.commit()
    return option


def update_option(option, status=None, **fields):
    status = _option_status(status) if status else None
    _apply(option, fields, OPTION_FIELDS)
    if status:
        _set_option_status(option, status)
    _touch(option.plan)
    db.session.commit()
    return option


def choose_option(option):
    return update_option(option, status=OptionStatus.chosen)


def delete_option(option):
    """Deletes its attachments; decisions that cited it are kept."""
    _delete_documents('plan_option', option.id)
    for decision in option.decisions:
        decision.option = None
    _touch(option.plan)
    db.session.delete(option)
    db.session.commit()


def add_decision(plan, summary, decided_by, option_id=None, **fields):
    """Raises PlanError for bad input or an option from another plan."""
    option = None
    if option_id:
        option = next((o for o in plan.options if o.id == option_id), None)
        if option is None:
            raise PlanError(f'Option {option_id} is not part of this plan.')
    decision = PlanDecision()
    _apply(decision, {'summary': summary, 'decided_by': decided_by, **fields}, DECISION_FIELDS)
    decision.decided_on = decision.decided_on or date.today()
    plan.decisions.append(decision)
    decision.option = option
    _touch(plan)
    db.session.commit()
    return decision


def delete_decision(decision):
    _touch(decision.plan)
    db.session.delete(decision)
    db.session.commit()


def find_plan(household_id, plan_id):
    return Plan.query.filter_by(id=plan_id, household_id=household_id).first()


def _find_child(model, household_id, child_id):
    return model.query.join(Plan).filter(model.id == child_id, Plan.household_id == household_id).first()


def find_requirement(household_id, requirement_id):
    return _find_child(PlanRequirement, household_id, requirement_id)


def find_option(household_id, option_id):
    return _find_child(PlanOption, household_id, option_id)


def find_decision(household_id, decision_id):
    return _find_child(PlanDecision, household_id, decision_id)


def _attachment_owner(target):
    """(entity_type, entity_id, household_id) for a Plan or PlanOption."""
    if isinstance(target, PlanOption):
        return 'plan_option', target.id, target.plan.household_id
    return 'plan', target.id, target.household_id


def _touch_and_commit(plan):
    _touch(plan)
    db.session.commit()


def _owning_plan(target):
    return target.plan if isinstance(target, PlanOption) else target


_doc_type = _choice(DocumentType, 'Document type')
_attachment_url = _url('Link')


def add_attachment_link(target, url, caption=None, doc_type=DocumentType.other):
    """Attach a web link to a plan or option. Raises PlanError (or ValueError for the caption)."""
    url = _attachment_url(url)
    if url is None:
        raise PlanError('Link is required.')
    entity_type, entity_id, household_id = _attachment_owner(target)
    document = document_service.save_and_link(
        household_id, entity_type, entity_id, _doc_type(doc_type).value, external_url=url, caption=caption,
    )
    _touch_and_commit(_owning_plan(target))
    return document


def add_attachment_file(target, filename, data, caption=None, doc_type=DocumentType.concept):
    """Attach an image or PDF (raw bytes) to a plan or option. Raises ValueError for a bad file."""
    doc_type = _doc_type(doc_type)
    entity_type, entity_id, household_id = _attachment_owner(target)
    document = document_service.save_bytes_and_link(
        household_id, entity_type, entity_id, doc_type.value, filename, data, caption=caption,
    )
    _touch_and_commit(_owning_plan(target))
    return document


def attachments_of(target):
    entity_type, entity_id, _ = _attachment_owner(target)
    return document_service.get_documents_for(entity_type, entity_id)


def remove_attachment(target, document_id):
    """Raises PlanError if the document isn't attached to this plan or option."""
    if not any(document.id == document_id for document in attachments_of(target)):
        raise PlanError(f'Document {document_id} is not attached here.')
    entity_type, entity_id, _ = _attachment_owner(target)
    document_service.unlink_and_maybe_delete(document_id, entity_type, entity_id)
    _touch_and_commit(_owning_plan(target))
