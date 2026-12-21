"""Plans as plain dicts (for MCP tools) and Markdown (for the context export and for
pasting into an AI tool). Kept apart from plan_service, which project_service and
vendor_quote_service import, because rendering a quote's stage needs project_service."""
from app import document_service, project_service
from app.models import QuoteStatus


def _money(value):
    return float(value) if value is not None else None


def _iso(value):
    return value.isoformat() if value is not None else None


def summary_dict(plan):
    return {
        'id': plan.id,
        'title': plan.title,
        'summary': plan.summary,
        'status': plan.status.value,
        'priority': plan.priority.value,
        'target_date': _iso(plan.target_date),
        'budget': _money(plan.budget),
        'parent_id': plan.parent_id,
        'updated_at': _iso(plan.updated_at),
    }


def document_dict(document):
    return {
        'id': document.id,
        'doc_type': document.doc_type.value,
        'caption': document.caption,
        'url': document.external_url,
        'filename': document.original_filename,
        'content_type': document.content_type,
    }


def requirement_dict(r):
    return {
        'id': r.id, 'plan_id': r.plan_id, 'text': r.text, 'category': r.category.value,
        'importance': r.importance.value, 'notes': r.notes,
    }


def option_dict(o):
    return {
        'id': o.id, 'plan_id': o.plan_id, 'name': o.name, 'status': o.status.value,
        'description': o.description, 'price': _money(o.price), 'product_url': o.product_url, 'notes': o.notes,
        'attachments': [document_dict(d) for d in document_service.get_documents_for('plan_option', o.id)],
    }


def decision_dict(d):
    return {
        'id': d.id, 'plan_id': d.plan_id, 'decided_on': _iso(d.decided_on), 'summary': d.summary,
        'rationale': d.rationale, 'decided_by': d.decided_by, 'option_id': d.option_id,
    }


def quote_dict(q):
    return {
        'id': q.id, 'vendor': q.vendor.name, 'quote_number': q.quote_number, 'description': q.description,
        'amount': _money(q.amount), 'status': q.status.value, 'project_stage': _quote_stage(q),
        'plan_id': q.plan_id,
    }


def _quote_stage(quote):
    return project_service.current_stage(quote)[1] if quote.status == QuoteStatus.accepted else None


def to_dict(plan):
    """Everything about a plan, with enough of each linked item (e.g. an appliance's
    dimensions and electrical specs) that an agent needn't look each one up."""
    return {
        **summary_dict(plan),
        'body': plan.body,
        'created_at': _iso(plan.created_at),
        'parent': {'id': plan.parent.id, 'title': plan.parent.title} if plan.parent else None,
        'sub_plans': [summary_dict(child) for child in plan.children],
        'rooms': [{'id': r.id, 'name': r.name, 'floor': r.floor} for r in plan.rooms],
        'zones': [{'id': z.id, 'name': z.name} for z in plan.zones],
        'appliances': [
            {
                'id': a.id, 'name': a.name, 'category': a.category_label, 'make': a.make,
                'model_number': a.model_number, 'install_date': _iso(a.install_date),
                'specs': dict(a.specs),
            }
            for a in plan.appliances
        ],
        'paint_colors': [
            {
                'id': c.id, 'manufacturer': c.manufacturer, 'color_name': c.color_name,
                'color_code': c.color_code, 'hex_color': c.hex_color, 'location': c.location,
            }
            for c in plan.paint_colors
        ],
        'vendors': [{'id': v.id, 'name': v.name, 'vendor_type': v.vendor_type_label} for v in plan.vendors],
        'quotes': [quote_dict(q) for q in plan.quotes],
        'requirements': [requirement_dict(r) for r in plan.requirements],
        'options': [option_dict(o) for o in plan.options],
        'decisions': [decision_dict(d) for d in plan.decisions],
        'attachments': [document_dict(d) for d in document_service.get_documents_for('plan', plan.id)],
    }


def _attachment_line(document):
    label = document.caption or document.original_filename or document.external_url
    where = f' — {document.external_url}' if document.external_url and document.caption else ''
    return f'- {label}{where} ({document.doc_type.value})'


def to_markdown(plan, heading_level=1):
    """heading_level lets the context export nest plans under its own headings."""
    h = '#' * heading_level
    lines = [f'{h} Plan #{plan.id}: {plan.title}', '']
    facts = [f'**Status:** {plan.status_label}', f'**Priority:** {plan.priority_label}']
    if plan.target_date:
        facts.append(f'**Target date:** {plan.target_date.isoformat()}')
    if plan.budget is not None:
        facts.append(f'**Budget:** ${plan.budget:,.2f}')
    if plan.parent:
        facts.append(f'**Part of:** {plan.parent.title} (plan #{plan.parent.id})')
    lines.append('  \n'.join(facts))
    if plan.summary:
        lines += ['', plan.summary]

    involves = (
        [f'Room: {r.name}' for r in plan.rooms]
        + [f'Zone: {z.name}' for z in plan.zones]
        + [
            f'Appliance: {a.name} ({a.category_label})'
            + (f' — {", ".join(f"{label}: {value}" for label, value in a.specs)}' if a.specs else '')
            for a in plan.appliances
        ]
        + [f'Paint: {" ".join(filter(None, [c.manufacturer, c.color_name, c.color_code]))}'
           for c in plan.paint_colors]
        + [f'Vendor: {v.name}' for v in plan.vendors]
    )
    if involves:
        lines += ['', f'{h}# Involves', ''] + [f'- {item}' for item in involves]
    if plan.body:
        lines += ['', f'{h}# Overview', '', plan.body]
    if plan.requirements:
        lines += ['', f'{h}# Requirements', '']
        lines += [
            f'- [{r.importance_label}] ({r.category_label}) {r.text}' + (f' — {r.notes}' if r.notes else '')
            for r in plan.requirements
        ]
    if plan.options:
        lines += ['', f'{h}# Options']
        for option in plan.options:
            lines += ['', f'{h}## {option.name} ({option.status_label})']
            details = []
            if option.price is not None:
                details.append(f'Price: ${option.price:,.2f}')
            if option.product_url:
                details.append(f'Link: {option.product_url}')
            if details:
                lines += ['', '  \n'.join(details)]
            for text in (option.description, option.notes):
                if text:
                    lines += ['', text]
            attachments = document_service.get_documents_for('plan_option', option.id)
            if attachments:
                lines += [''] + [_attachment_line(d) for d in attachments]
    if plan.quotes:
        lines += ['', f'{h}# Quotes', '']
        for quote in plan.quotes:
            amount = f'${quote.amount:,.2f}' if quote.amount is not None else 'no amount'
            stage = _quote_stage(quote)
            lines.append(
                f'- {quote.vendor.name}: {quote.description or quote.quote_number or "quote"} — {amount}, '
                f'{quote.status.value}' + (f' (project: {stage})' if stage else '')
            )
    if plan.decisions:
        lines += ['', f'{h}# Decisions', '']
        lines += [
            f'- {d.decided_on.isoformat()}: {d.summary}' + (f' — {d.rationale}' if d.rationale else '')
            + f' ({d.decided_by})'
            for d in plan.decisions
        ]
    attachments = document_service.get_documents_for('plan', plan.id)
    if attachments:
        lines += ['', f'{h}# Attachments', ''] + [_attachment_line(d) for d in attachments]
    if plan.children:
        lines += ['', f'{h}# Sub-plans', '']
        lines += [f'- #{c.id} {c.title} ({c.status_label}, {c.priority_label})' for c in plan.children]
    return '\n'.join(lines) + '\n'
