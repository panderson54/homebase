from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app import document_service, plan_serializer, plan_service, vendor_quote_service
from app.models import Appliance, PaintColor, Room, Vendor, Zone
from app.plan_data import (
    OPTION_STATUS_LABELS, PRIORITY_LABELS, REQUIREMENT_CATEGORY_LABELS, REQUIREMENT_IMPORTANCE_LABELS,
    STATUS_LABELS,
)
from app.routes import main_bp
from app.routes.helpers import get_household_plan_or_404, get_plan_item_or_404

PLAN_FIELDS = ('title', 'summary', 'body', 'status', 'priority', 'target_date', 'budget')
LINK_FIELDS = {
    'room': 'room_ids', 'zone': 'zone_ids', 'appliance': 'appliance_ids',
    'paint_color': 'paint_color_ids', 'vendor': 'vendor_ids',
}
REQUIREMENT_FIELDS = ('text', 'category', 'importance', 'notes')
OPTION_FIELDS = ('name', 'description', 'price', 'product_url', 'notes')
DECISION_FIELDS = ('summary', 'rationale', 'decided_on', 'decided_by')
# Done and Shelved come last and start collapsed on the list page.
CLOSED_STATUSES = ('done', 'shelved')


def _fields(form, names):
    """The named fields present in the form; a blank one means "empty it"."""
    return {name: form.get(name, '') for name in names if name in form}


def _link_ids(form):
    return {
        entity_type: [int(value) for value in form.getlist(field) if value.isdigit()]
        for entity_type, field in LINK_FIELDS.items()
    }


def _parent_id(form):
    value = form.get('parent_id', '').strip()
    return int(value) if value.isdigit() else None


def _attempt(action, *args, **kwargs):
    """Run a plan_service call; on invalid input flash why and return None."""
    try:
        return action(*args, **kwargs)
    except ValueError as e:
        flash(str(e), 'danger')
        return None


def _to_detail(plan, anchor=None):
    return redirect(url_for('main.plan_detail', plan_id=plan.id, _anchor=anchor))


def _form_choices(household_id, plan=None):
    def by_household(model, *order):
        return model.query.filter_by(household_id=household_id).order_by(*order).all()

    excluded = {plan.id} if plan else set()
    return {
        'rooms': by_household(Room, Room.floor, Room.name),
        'zones': by_household(Zone, Zone.name),
        'appliances': by_household(Appliance, Appliance.name),
        'paint_colors': by_household(PaintColor, PaintColor.location),
        'vendors': by_household(Vendor, Vendor.name),
        'parents': [p for p in plan_service.list_plans(household_id) if p.id not in excluded],
        'status_labels': STATUS_LABELS,
        'priority_labels': PRIORITY_LABELS,
    }


def _form_from_plan(plan):
    return {
        'title': plan.title, 'summary': plan.summary or '', 'body': plan.body or '',
        'status': plan.status.value, 'priority': plan.priority.value,
        'target_date': plan.target_date.isoformat() if plan.target_date else '',
        'budget': f'{plan.budget:.2f}' if plan.budget is not None else '',
        'parent_id': str(plan.parent_id or ''),
        **{field: [str(item.id) for item in getattr(plan, plan_service.LINKABLE[entity_type][1])]
           for entity_type, field in LINK_FIELDS.items()},
    }


def _form_from_request(form):
    return {**form.to_dict(), **{field: form.getlist(field) for field in LINK_FIELDS.values()}}


def _render_form(plan, form, status=200):
    return render_template(
        'plans/form.html', plan=plan, form=form, **_form_choices(current_user.household_id, plan),
    ), status


@main_bp.route('/plans')
@login_required
def plan_list():
    priority = request.args.get('priority') if request.args.get('priority') in PRIORITY_LABELS else None
    room_id = request.args.get('room_id', type=int)
    plans = plan_service.list_plans(current_user.household_id, priority=priority, room_id=room_id)
    groups = [
        (status, label, [p for p in plans if p.status.value == status])
        for status, label in STATUS_LABELS.items()
    ]
    return render_template(
        'plans/list.html', groups=groups, closed_statuses=CLOSED_STATUSES, priority=priority, room_id=room_id,
        priority_labels=PRIORITY_LABELS,
        rooms=Room.query.filter_by(household_id=current_user.household_id).order_by(Room.name).all(),
        thumbnails=document_service.first_images_for_many('plan', [p.id for p in plans]),
    )


@main_bp.route('/plans/new', methods=['GET', 'POST'])
@login_required
def plan_new():
    if request.method == 'GET':
        # "New plan" links from an appliance, zone or room page arrive with that item preselected.
        prefilled_links = {
            field: [request.args[entity_type + '_id']]
            for entity_type, field in LINK_FIELDS.items() if request.args.get(entity_type + '_id', '').isdigit()
        }
        form = {'status': 'idea', 'priority': 'medium', 'parent_id': request.args.get('parent_id', ''),
                **prefilled_links}
        return _render_form(None, form)

    plan = _attempt(
        plan_service.create_plan, current_user.household_id, request.form.get('title', ''),
        parent_id=_parent_id(request.form), links=_link_ids(request.form),
        **_fields(request.form, PLAN_FIELDS[1:]),
    )
    if plan is None:
        return _render_form(None, _form_from_request(request.form), 400)
    return _to_detail(plan)


@main_bp.route('/plans/<int:plan_id>')
@login_required
def plan_detail(plan_id):
    plan = get_household_plan_or_404(plan_id)
    return render_template(
        'plans/detail.html', plan=plan,
        attachments=plan_service.attachments_of(plan),
        option_attachments={option.id: plan_service.attachments_of(option) for option in plan.options},
        markdown=plan_serializer.to_markdown(plan),
        attachable_quotes=vendor_quote_service.household_quotes(plan.household_id, without_plan=True),
        quote_stages={quote.id: plan_serializer.quote_stage(quote) for quote in plan.quotes},
        category_labels=REQUIREMENT_CATEGORY_LABELS, importance_labels=REQUIREMENT_IMPORTANCE_LABELS,
        option_status_labels=OPTION_STATUS_LABELS,
    )


@main_bp.route('/plans/<int:plan_id>/edit', methods=['GET', 'POST'])
@login_required
def plan_edit(plan_id):
    plan = get_household_plan_or_404(plan_id)
    if request.method == 'GET':
        return _render_form(plan, _form_from_plan(plan))

    updated = _attempt(
        plan_service.update_plan, plan, parent_id=_parent_id(request.form), links=_link_ids(request.form),
        **_fields(request.form, PLAN_FIELDS),
    )
    if updated is None:
        return _render_form(plan, _form_from_request(request.form), 400)
    return _to_detail(plan)


@main_bp.route('/plans/<int:plan_id>/delete', methods=['POST'])
@login_required
def plan_delete(plan_id):
    plan = get_household_plan_or_404(plan_id)
    title = plan.title
    plan_service.delete_plan(plan)
    flash(f'Deleted plan "{title}".', 'success')
    return redirect(url_for('main.plan_list'))


@main_bp.route('/plans/<int:plan_id>/requirements', methods=['POST'])
@login_required
def plan_requirement_add(plan_id):
    plan = get_household_plan_or_404(plan_id)
    fields = _fields(request.form, REQUIREMENT_FIELDS)
    _attempt(plan_service.add_requirement, plan, fields.pop('text', ''), **fields)
    return _to_detail(plan, 'requirements')


@main_bp.route('/plans/<int:plan_id>/requirements/<int:requirement_id>', methods=['POST'])
@login_required
def plan_requirement_update(plan_id, requirement_id):
    plan = get_household_plan_or_404(plan_id)
    requirement = get_plan_item_or_404(plan.requirements, requirement_id)
    _attempt(plan_service.update_requirement, requirement, **_fields(request.form, REQUIREMENT_FIELDS))
    return _to_detail(plan, 'requirements')


@main_bp.route('/plans/<int:plan_id>/requirements/<int:requirement_id>/delete', methods=['POST'])
@login_required
def plan_requirement_delete(plan_id, requirement_id):
    plan = get_household_plan_or_404(plan_id)
    plan_service.delete_requirement(get_plan_item_or_404(plan.requirements, requirement_id))
    return _to_detail(plan, 'requirements')


@main_bp.route('/plans/<int:plan_id>/options', methods=['POST'])
@login_required
def plan_option_add(plan_id):
    plan = get_household_plan_or_404(plan_id)
    fields = _fields(request.form, OPTION_FIELDS)
    option = _attempt(plan_service.add_option, plan, fields.pop('name', ''), **fields)
    return _to_detail(plan, f'option-{option.id}' if option else 'options')


@main_bp.route('/plans/<int:plan_id>/options/<int:option_id>', methods=['POST'])
@login_required
def plan_option_update(plan_id, option_id):
    plan = get_household_plan_or_404(plan_id)
    option = get_plan_item_or_404(plan.options, option_id)
    _attempt(plan_service.update_option, option, **_fields(request.form, OPTION_FIELDS))
    return _to_detail(plan, f'option-{option.id}')


@main_bp.route('/plans/<int:plan_id>/options/<int:option_id>/status', methods=['POST'])
@login_required
def plan_option_status(plan_id, option_id):
    plan = get_household_plan_or_404(plan_id)
    option = get_plan_item_or_404(plan.options, option_id)
    _attempt(plan_service.update_option, option, status=request.form.get('status', ''))
    return _to_detail(plan, f'option-{option.id}')


@main_bp.route('/plans/<int:plan_id>/options/<int:option_id>/delete', methods=['POST'])
@login_required
def plan_option_delete(plan_id, option_id):
    plan = get_household_plan_or_404(plan_id)
    plan_service.delete_option(get_plan_item_or_404(plan.options, option_id))
    return _to_detail(plan, 'options')


@main_bp.route('/plans/<int:plan_id>/quotes', methods=['POST'])
@login_required
def plan_quote_attach(plan_id):
    plan = get_household_plan_or_404(plan_id)
    quote_id = request.form.get('quote_id', type=int)
    if quote_id is None:
        flash('Choose a quote to attach.', 'danger')
    else:
        _attempt(plan_service.link, plan, 'quote', quote_id)
    return _to_detail(plan, 'quotes')


@main_bp.route('/plans/<int:plan_id>/quotes/<int:quote_id>/detach', methods=['POST'])
@login_required
def plan_quote_detach(plan_id, quote_id):
    plan = get_household_plan_or_404(plan_id)
    quote = get_plan_item_or_404(plan.quotes, quote_id)
    plan_service.unlink(plan, 'quote', quote.id)
    return _to_detail(plan, 'quotes')


@main_bp.route('/plans/<int:plan_id>/decisions', methods=['POST'])
@login_required
def plan_decision_add(plan_id):
    plan = get_household_plan_or_404(plan_id)
    fields = {'decided_by': current_user.name, **_fields(request.form, DECISION_FIELDS)}
    option_id = request.form.get('option_id', type=int)
    _attempt(plan_service.add_decision, plan, fields.pop('summary', ''), fields.pop('decided_by'),
             option_id=option_id, **fields)
    return _to_detail(plan, 'decisions')


@main_bp.route('/plans/<int:plan_id>/decisions/<int:decision_id>/delete', methods=['POST'])
@login_required
def plan_decision_delete(plan_id, decision_id):
    plan = get_household_plan_or_404(plan_id)
    plan_service.delete_decision(get_plan_item_or_404(plan.decisions, decision_id))
    return _to_detail(plan, 'decisions')


def _add_attachment(target):
    """A file upload goes through the same checks as an agent's upload; else a link."""
    upload = request.files.get('file')
    caption = request.form.get('caption')
    doc_type = request.form.get('doc_type') or None
    if upload and upload.filename:
        _attempt(plan_service.add_attachment_file, target, upload.filename, upload.read(), caption,
                 doc_type or 'concept')
    elif request.form.get('external_url', '').strip():
        _attempt(plan_service.add_attachment_link, target, request.form['external_url'], caption,
                 doc_type or 'other')
    else:
        flash('Choose a file (PDF, PNG, JPG, WEBP) or enter a link.', 'danger')


@main_bp.route('/plans/<int:plan_id>/attachments', methods=['POST'])
@login_required
def plan_attachment_add(plan_id):
    plan = get_household_plan_or_404(plan_id)
    _add_attachment(plan)
    return _to_detail(plan, 'attachments')


@main_bp.route('/plans/<int:plan_id>/attachments/<int:document_id>/delete', methods=['POST'])
@login_required
def plan_attachment_delete(plan_id, document_id):
    plan = get_household_plan_or_404(plan_id)
    _attempt(plan_service.remove_attachment, plan, document_id)
    return _to_detail(plan, 'attachments')


@main_bp.route('/plans/<int:plan_id>/options/<int:option_id>/attachments', methods=['POST'])
@login_required
def plan_option_attachment_add(plan_id, option_id):
    plan = get_household_plan_or_404(plan_id)
    option = get_plan_item_or_404(plan.options, option_id)
    _add_attachment(option)
    return _to_detail(plan, f'option-{option.id}')


@main_bp.route('/plans/<int:plan_id>/options/<int:option_id>/attachments/<int:document_id>/delete',
               methods=['POST'])
@login_required
def plan_option_attachment_delete(plan_id, option_id, document_id):
    plan = get_household_plan_or_404(plan_id)
    option = get_plan_item_or_404(plan.options, option_id)
    _attempt(plan_service.remove_attachment, option, document_id)
    return _to_detail(plan, f'option-{option.id}')
