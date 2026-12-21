"""A basic MCP (Model Context Protocol) server exposing Homebase's services
feature to an LLM client: logging a vendor service visit against an
existing appliance or zone, resolving an existing vendor or quick-adding a
stub for a new one. Deliberately does not expose creating appliances,
zones, or rooms — those stay a manual, browsable step in the web app.

It also lets agents file and read feature requests (the /agent-request page),
but not approve/deny them — reviewing stays with the homeowner.

And it gives agents full read/write access to plans (proposed projects: see
plan_instructions), including uploading and viewing images, except deleting a
whole plan, which stays a human action in the web app.

Homebase is single-household (see README), so this operates on the one
Household row rather than needing a login/session of its own.

Two ways to reach it, both via create_mcp_server():
- locally over stdio: `.venv/bin/python -m app.mcp_server`
- remotely over HTTPS at /mcp with a bearer token (see app/mcp_http.py)
"""
import base64
import binascii
import functools
from datetime import date

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from app import (
    create_app, document_service, feature_request_service, plan_serializer, plan_service,
    service_record_service, vendor_quote_service, vendor_service,
)
from app.feature_request_data import STATUS_LABELS, agent_instructions_text
from app.models import Appliance, FeatureRequest, Household, PaintColor, Room, ServiceCategory, Vendor, Zone
from app.plan_data import agent_instructions_text as plan_agent_instructions_text


def _household():
    household = Household.query.first()
    if household is None:
        raise ValueError('No household exists yet — sign in to the web app once first.')
    return household


def list_appliances() -> list[dict]:
    """List appliances a service visit can be logged against."""
    household = _household()
    return [
        {'id': a.id, 'name': a.name, 'category': a.category_label, 'room': a.room.name if a.room else None}
        for a in Appliance.query.filter_by(household_id=household.id).order_by(Appliance.name).all()
    ]


def list_zones() -> list[dict]:
    """List zones (roof, gutters, garden, etc.) a service visit can be logged against."""
    household = _household()
    return [
        {'id': z.id, 'name': z.name}
        for z in Zone.query.filter_by(household_id=household.id).order_by(Zone.name).all()
    ]


def list_vendors() -> list[dict]:
    """List vendors already on file, to check before adding a new one."""
    household = _household()
    return [
        {'id': v.id, 'name': v.name, 'vendor_type': v.vendor_type_label}
        for v in Vendor.query.filter_by(household_id=household.id).order_by(Vendor.name).all()
    ]


def create_service(
    service_date: str,
    appliance_id: int | None = None,
    zone_id: int | None = None,
    vendor_id: int | None = None,
    vendor_name: str | None = None,
    vendor_type: str | None = None,
    notes: str | None = None,
    cost: float | None = None,
    category: str = 'maintenance',
) -> dict:
    """Log a vendor service visit against an existing appliance or zone.

    Pass exactly one of appliance_id/zone_id (use list_appliances/list_zones
    to find the id) — this never creates a new appliance, zone, or room.
    For the vendor, pass exactly one of vendor_id (an existing vendor from
    list_vendors) or vendor_name: a name matching an existing vendor reuses
    it, otherwise a new vendor stub is created (optionally tagged with
    vendor_type, e.g. "hvac", "plumbing").
    """
    household = _household()

    if bool(appliance_id) == bool(zone_id):
        raise ValueError('Pass exactly one of appliance_id or zone_id.')
    appliance = zone = None
    if appliance_id:
        appliance = Appliance.query.filter_by(id=appliance_id, household_id=household.id).first()
        if appliance is None:
            raise ValueError(f'No appliance {appliance_id} in this household.')
    else:
        zone = Zone.query.filter_by(id=zone_id, household_id=household.id).first()
        if zone is None:
            raise ValueError(f'No zone {zone_id} in this household.')

    if bool(vendor_id) == bool(vendor_name):
        raise ValueError('Pass exactly one of vendor_id or vendor_name.')
    vendor_created = False
    if vendor_id:
        vendor = Vendor.query.filter_by(id=vendor_id, household_id=household.id).first()
        if vendor is None:
            raise ValueError(f'No vendor {vendor_id} in this household.')
    else:
        vendor, vendor_created = vendor_service.find_or_create_by_name(household.id, vendor_name, vendor_type)

    try:
        parsed_date = date.fromisoformat(service_date)
    except ValueError:
        raise ValueError('service_date must be in YYYY-MM-DD format.')
    try:
        category = ServiceCategory(category)
    except ValueError:
        raise ValueError(f'category must be one of {[c.value for c in ServiceCategory]}.')

    record = service_record_service.create(
        household_id=household.id, vendor=vendor, service_date=parsed_date,
        appliance=appliance, zone=zone, notes=notes, cost=cost, category=category,
    )
    return {
        'service_record_id': record.id,
        'vendor': {'id': vendor.id, 'name': vendor.name, 'created': vendor_created},
        'appliance_id': appliance.id if appliance else None,
        'zone_id': zone.id if zone else None,
        'service_date': record.service_date.isoformat(),
        'category': record.category.value,
    }


def _feature_request(household, request_id):
    feature_request = FeatureRequest.query.filter_by(id=request_id, household_id=household.id).first()
    if feature_request is None:
        raise ValueError(f'No feature request {request_id} in this household.')
    return feature_request


def feature_request_instructions() -> str:
    """How to write a useful feature request, and every field's meaning and allowed values.
    Read this before submit_feature_request."""
    return agent_instructions_text()


def list_feature_requests(status: str | None = None) -> list[dict]:
    """List feature requests (newest first; unread oldest first), optionally filtered by status
    (unread, approved, denied, implemented). Check this for duplicates before submitting."""
    household = _household()
    if status is not None and status not in STATUS_LABELS:
        raise ValueError(f'status must be one of {list(STATUS_LABELS)}.')
    return [
        feature_request_service.summary_dict(fr)
        for fr in feature_request_service.list_for_household(household.id, status)
    ]


def get_feature_request(request_id: int) -> dict:
    """Get one feature request in full, including a `markdown` rendering to use as a build spec."""
    feature_request = _feature_request(_household(), request_id)
    return {
        **feature_request_service.full_dict(feature_request),
        'markdown': feature_request_service.to_markdown(feature_request),
    }


def submit_feature_request(
    title: str,
    summary: str,
    request_type: str,
    area: str,
    trying_to_do: str,
    problem: str,
    proposed_behavior: str,
    acceptance_criteria: str,
    priority: str,
    submitted_by: str,
    priority_reason: str | None = None,
    page_url: str | None = None,
    workaround: str | None = None,
    data_entities: str | None = None,
    implementation_notes: str | None = None,
    out_of_scope: str | None = None,
    related_requests: str | None = None,
    context_url: str | None = None,
) -> dict:
    """File a new feature request (status starts as unread). Call feature_request_instructions
    first for field guidance and allowed values; acceptance_criteria is one check per line.
    All validation errors are reported together so they can be fixed in one retry."""
    fields = dict(locals())
    feature_request = feature_request_service.create(_household().id, fields)
    return feature_request_service.summary_dict(feature_request)


def update_feature_request(
    request_id: int,
    title: str | None = None,
    summary: str | None = None,
    request_type: str | None = None,
    area: str | None = None,
    trying_to_do: str | None = None,
    problem: str | None = None,
    proposed_behavior: str | None = None,
    acceptance_criteria: str | None = None,
    priority: str | None = None,
    submitted_by: str | None = None,
    priority_reason: str | None = None,
    page_url: str | None = None,
    workaround: str | None = None,
    data_entities: str | None = None,
    implementation_notes: str | None = None,
    out_of_scope: str | None = None,
    related_requests: str | None = None,
    context_url: str | None = None,
) -> dict:
    """Edit an existing feature request — e.g. add your use case to a duplicate's trying_to_do
    instead of filing a new one. Only the fields you pass change; each replaces the whole
    field, so include the existing text when appending. Never changes status."""
    fields = dict(locals())
    changes = {k: v for k, v in fields.items() if k in feature_request_service.FIELD_NAMES and v is not None}
    feature_request = _feature_request(_household(), request_id)
    feature_request_service.update(feature_request, {**feature_request_service.form_values(feature_request), **changes})
    return feature_request_service.summary_dict(feature_request)


def list_rooms() -> list[dict]:
    """List rooms a plan can be linked to."""
    household = _household()
    return [
        {'id': r.id, 'name': r.name, 'floor': r.floor}
        for r in Room.query.filter_by(household_id=household.id).order_by(Room.name).all()
    ]


def list_paint_colors() -> list[dict]:
    """List paint colors on file (with where they're used) that a plan can be linked to."""
    household = _household()
    return [
        {
            'id': c.id, 'location': c.location, 'manufacturer': c.manufacturer,
            'color_name': c.color_name, 'color_code': c.color_code, 'hex_color': c.hex_color,
        }
        for c in PaintColor.query.filter_by(household_id=household.id).order_by(PaintColor.location).all()
    ]


def list_quotes(vendor_id: int | None = None, without_plan: bool = False) -> list[dict]:
    """List vendor quotes, newest first, optionally for one vendor or only those not yet on a plan."""
    household = _household()
    return [
        plan_serializer.quote_dict(q)
        for q in vendor_quote_service.household_quotes(household.id, vendor_id, without_plan)
    ]


def get_appliance(appliance_id: int) -> dict:
    """Get one appliance's details: make, model, specs (dimensions, electrical, capacity...),
    install date and room. Use it to size or spec a replacement."""
    household = _household()
    appliance = Appliance.query.filter_by(id=appliance_id, household_id=household.id).first()
    if appliance is None:
        raise ValueError(f'No appliance {appliance_id} in this household.')
    return {
        'id': appliance.id, 'name': appliance.name, 'category': appliance.category_label,
        'make': appliance.make, 'model_number': appliance.model_number,
        'manufacture_year': appliance.manufacture_year,
        'install_date': appliance.install_date.isoformat() if appliance.install_date else None,
        'room': appliance.room.name if appliance.room else None,
        'zone': appliance.zone.name if appliance.zone else None,
        'specs': dict(appliance.specs), 'notes': appliance.notes,
        'plan_ids': [p.id for p in appliance.plans],
    }


def _found(item, label, item_id):
    if item is None:
        raise ValueError(f'No {label} {item_id} in this household.')
    return item


def _plan(plan_id):
    return _found(plan_service.find_plan(_household().id, plan_id), 'plan', plan_id)


def _changes(given, clear, clearable):
    """The fields to update: those given (None means "leave as is"), plus those named in
    clear, emptied. Tool arguments can't otherwise tell "unchanged" from "remove"."""
    changes = {name: value for name, value in given.items() if value is not None}
    for name in clear or []:
        if name not in clearable:
            raise ValueError(f'clear can only name: {", ".join(clearable)}.')
        changes[name] = None
    return changes


def plan_instructions() -> str:
    """How to organize a plan (body, requirements, options, decisions, links, attachments) and
    every field's allowed values. Read this before creating or editing plans."""
    return plan_agent_instructions_text()


def list_plans(
    status: str | None = None,
    priority: str | None = None,
    room_id: int | None = None,
    appliance_id: int | None = None,
    zone_id: int | None = None,
    parent_id: int | None = None,
) -> list[dict]:
    """List plans (most urgent first, then soonest target date), optionally filtered.
    Check here for an existing plan before creating one."""
    household = _household()
    return [
        plan_serializer.summary_dict(p)
        for p in plan_service.list_plans(household.id, status, priority, room_id, appliance_id, zone_id, parent_id)
    ]


def get_plan(plan_id: int) -> dict:
    """Get one plan in full: body, linked rooms/zones/appliances (with specs)/paint/vendors/quotes,
    requirements, options with their attachments, decisions, attachments, sub-plans, and a
    `markdown` rendering of it all."""
    plan = _plan(plan_id)
    return {**plan_serializer.to_dict(plan), 'markdown': plan_serializer.to_markdown(plan)}


def create_plan(
    title: str,
    summary: str | None = None,
    body: str | None = None,
    status: str = 'idea',
    priority: str = 'medium',
    target_date: str | None = None,
    budget: float | None = None,
    parent_id: int | None = None,
    room_ids: list[int] | None = None,
    zone_ids: list[int] | None = None,
    appliance_ids: list[int] | None = None,
    paint_color_ids: list[int] | None = None,
    vendor_ids: list[int] | None = None,
    quote_ids: list[int] | None = None,
) -> dict:
    """Create a plan, optionally linked to existing rooms, zones, appliances, paint colors,
    vendors and quotes, and nested under a parent plan. summary is one line (max 300 chars);
    body is Markdown. Nothing is saved if any field or id is invalid."""
    links = {
        'room': room_ids, 'zone': zone_ids, 'appliance': appliance_ids,
        'paint_color': paint_color_ids, 'vendor': vendor_ids, 'quote': quote_ids,
    }
    plan = plan_service.create_plan(
        _household().id, title, parent_id=parent_id,
        links={entity_type: ids for entity_type, ids in links.items() if ids},
        summary=summary, body=body, status=status, priority=priority, target_date=target_date, budget=budget,
    )
    return plan_serializer.summary_dict(plan)


def update_plan(
    plan_id: int,
    title: str | None = None,
    summary: str | None = None,
    body: str | None = None,
    body_append: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    target_date: str | None = None,
    budget: float | None = None,
    parent_id: int | None = None,
    clear: list[str] | None = None,
) -> dict:
    """Change a plan's fields. Only the fields you pass change; body replaces the whole body,
    body_append adds a paragraph to the end of it. To empty a field, name it in clear (summary,
    body, target_date, budget, parent_id; clearing parent_id makes it a top-level plan)."""
    plan = _plan(plan_id)
    changes = _changes(
        {'title': title, 'summary': summary, 'body': body, 'status': status, 'priority': priority,
         'target_date': target_date, 'budget': budget, 'parent_id': parent_id},
        clear, ('summary', 'body', 'target_date', 'budget', 'parent_id'),
    )
    if 'parent_id' not in changes:
        changes['parent_id'] = ...
    plan_service.update_plan(plan, body_append=body_append, **changes)
    return plan_serializer.summary_dict(plan)


def link_to_plan(plan_id: int, entity_type: str, entity_id: int) -> dict:
    """Link a room, zone, appliance, paint_color, vendor or quote (entity_type) to a plan.
    A quote belongs to one plan at most; linking an accepted quote moves the plan forward."""
    plan = plan_service.link(_plan(plan_id), entity_type, entity_id)
    return plan_serializer.summary_dict(plan)


def unlink_from_plan(plan_id: int, entity_type: str, entity_id: int) -> dict:
    """Remove a link made with link_to_plan. Nothing linked is deleted."""
    plan = plan_service.unlink(_plan(plan_id), entity_type, entity_id)
    return plan_serializer.summary_dict(plan)


def _requirement(requirement_id):
    return _found(plan_service.find_requirement(_household().id, requirement_id), 'requirement', requirement_id)


def add_requirement(
    plan_id: int, text: str, category: str = 'other', importance: str = 'must', notes: str | None = None,
) -> dict:
    """Add one requirement to a plan (max 300 chars; put detail in notes). See plan_instructions
    for category and importance values."""
    requirement = plan_service.add_requirement(
        _plan(plan_id), text, category=category, importance=importance, notes=notes,
    )
    return plan_serializer.requirement_dict(requirement)


def update_requirement(
    requirement_id: int,
    text: str | None = None,
    category: str | None = None,
    importance: str | None = None,
    notes: str | None = None,
    sort_order: int | None = None,
    clear: list[str] | None = None,
) -> dict:
    """Change a requirement. Only the fields you pass change; name notes in clear to empty it."""
    requirement = _requirement(requirement_id)
    changes = _changes(
        {'text': text, 'category': category, 'importance': importance, 'notes': notes, 'sort_order': sort_order},
        clear, ('notes',),
    )
    return plan_serializer.requirement_dict(plan_service.update_requirement(requirement, **changes))


def delete_requirement(requirement_id: int) -> str:
    """Delete a requirement."""
    plan_service.delete_requirement(_requirement(requirement_id))
    return f'Deleted requirement {requirement_id}.'


def _option(option_id):
    return _found(plan_service.find_option(_household().id, option_id), 'option', option_id)


def add_option(
    plan_id: int,
    name: str,
    description: str | None = None,
    price: float | None = None,
    product_url: str | None = None,
    notes: str | None = None,
    status: str = 'considering',
) -> dict:
    """Add a candidate (a product, design or approach) to compare within a plan. Attach its
    images and links with upload_plan_image / add_plan_link using option_id."""
    option = plan_service.add_option(
        _plan(plan_id), name, status=status, description=description, price=price,
        product_url=product_url, notes=notes,
    )
    return plan_serializer.option_dict(option)


def update_option(
    option_id: int,
    name: str | None = None,
    description: str | None = None,
    price: float | None = None,
    product_url: str | None = None,
    notes: str | None = None,
    status: str | None = None,
    sort_order: int | None = None,
    clear: list[str] | None = None,
) -> dict:
    """Change an option, including its status (considering, chosen, rejected). Only the fields
    you pass change; name description, price, product_url or notes in clear to empty them."""
    option = _option(option_id)
    changes = _changes(
        {'name': name, 'description': description, 'price': price, 'product_url': product_url,
         'notes': notes, 'sort_order': sort_order},
        clear, ('description', 'price', 'product_url', 'notes'),
    )
    return plan_serializer.option_dict(plan_service.update_option(option, status=status, **changes))


def choose_option(option_id: int) -> dict:
    """Mark an option as the chosen one; the plan's previous choice goes back to considering.
    Consider also recording why with add_decision."""
    return plan_serializer.option_dict(plan_service.choose_option(_option(option_id)))


def delete_option(option_id: int) -> str:
    """Delete an option and its attachments. Decisions that referred to it are kept."""
    plan_service.delete_option(_option(option_id))
    return f'Deleted option {option_id}.'


def add_decision(
    plan_id: int,
    summary: str,
    decided_by: str,
    rationale: str | None = None,
    option_id: int | None = None,
    decided_on: str | None = None,
) -> dict:
    """Record something settled about a plan and why. decided_by is who decided (your name, or
    the user's if you're recording their choice); option_id links it to one of the plan's options;
    decided_on defaults to today."""
    decision = plan_service.add_decision(
        _plan(plan_id), summary, decided_by, option_id=option_id, rationale=rationale, decided_on=decided_on,
    )
    return plan_serializer.decision_dict(decision)


def delete_decision(decision_id: int) -> str:
    """Delete a decision recorded by mistake."""
    decision = _found(plan_service.find_decision(_household().id, decision_id), 'decision', decision_id)
    plan_service.delete_decision(decision)
    return f'Deleted decision {decision_id}.'


def _attachment_target(plan_id, option_id):
    if bool(plan_id) == bool(option_id):
        raise ValueError('Pass exactly one of plan_id or option_id.')
    return _plan(plan_id) if plan_id else _option(option_id)


def _decode_base64(data):
    # Tolerate a data: URL prefix and line breaks, which agents often include.
    if data.startswith('data:') and ',' in data:
        data = data.split(',', 1)[1]
    data = ''.join(data.split())
    if len(data) > (document_service.MAX_BYTES_UPLOAD * 4) // 3 + 4:
        raise ValueError(f'The file is larger than {document_service.MAX_BYTES_UPLOAD // (1024 * 1024)} MB.')
    try:
        return base64.b64decode(data, validate=True)
    except binascii.Error:
        raise ValueError('image_base64 is not valid base64.') from None


def add_plan_link(
    url: str,
    caption: str,
    plan_id: int | None = None,
    option_id: int | None = None,
    doc_type: str = 'other',
) -> dict:
    """Attach a web link (product page, article, inspiration) to a plan or to one of its options
    (pass exactly one of plan_id/option_id). The link is stored, not fetched. doc_type is one of
    photo, manual, receipt, floor_plan, inspection_report, quote, invoice, concept, spec_sheet, other."""
    document = plan_service.add_attachment_link(_attachment_target(plan_id, option_id), url, caption, doc_type)
    return plan_serializer.document_dict(document)


def upload_plan_image(
    filename: str,
    image_base64: str,
    caption: str,
    plan_id: int | None = None,
    option_id: int | None = None,
    doc_type: str = 'concept',
) -> dict:
    """Upload an image (png, jpg, jpeg, webp) or a pdf, base64-encoded, max 10 MB, to a plan or
    to one of its options (pass exactly one of plan_id/option_id). filename's extension sets the
    type. Use doc_type concept for renders and mockups, photo for photos of the house."""
    target = _attachment_target(plan_id, option_id)
    document = plan_service.add_attachment_file(target, filename, _decode_base64(image_base64), caption, doc_type)
    return plan_serializer.document_dict(document)


def _document(document_id):
    return _found(document_service.find_household_document(_household().id, document_id), 'document', document_id)


def get_attachment_image(document_id: int) -> Image:
    """View an uploaded image (any attachment id from get_plan, e.g. a concept image), scaled
    down to fit 1568 px."""
    data, image_format = document_service.image_preview(_document(document_id))
    return Image(data=data, format=image_format)


def update_attachment_caption(document_id: int, caption: str) -> dict:
    """Change an attachment's caption (an empty string removes it)."""
    return plan_serializer.document_dict(document_service.update_caption(_document(document_id), caption))


def remove_plan_attachment(document_id: int, plan_id: int | None = None, option_id: int | None = None) -> str:
    """Detach an attachment from a plan or option (pass exactly one); the file is deleted once
    nothing else uses it."""
    plan_service.remove_attachment(_attachment_target(plan_id, option_id), document_id)
    return f'Removed attachment {document_id}.'


TOOLS = (
    list_appliances, list_zones, list_vendors, create_service,
    feature_request_instructions, list_feature_requests, get_feature_request,
    submit_feature_request, update_feature_request,
    list_rooms, list_paint_colors, list_quotes, get_appliance,
    plan_instructions, list_plans, get_plan, create_plan, update_plan, link_to_plan, unlink_from_plan,
    add_requirement, update_requirement, delete_requirement,
    add_option, update_option, choose_option, delete_option,
    add_decision, delete_decision,
    add_plan_link, upload_plan_image, get_attachment_image, update_attachment_caption, remove_plan_attachment,
)


def _in_app_context(flask_app, tool):
    # The SDK runs sync tools on worker threads, so each call opens its own app
    # context (and DB session) instead of relying on one pushed elsewhere.
    @functools.wraps(tool)
    def wrapper(*args, **kwargs):
        with flask_app.app_context():
            try:
                return tool(*args, **kwargs)
            except ValueError as e:
                # The tools raise ValueError for bad input the agent can fix; the SDK
                # hides any message not raised as ToolError, so pass these through.
                raise ToolError(str(e)) from e
    return wrapper


def create_mcp_server(flask_app):
    server = MCPServer('homebase-services')
    for tool in TOOLS:
        server.add_tool(_in_app_context(flask_app, tool))
    return server


if __name__ == '__main__':
    create_mcp_server(create_app()).run()
