from flask import render_template, url_for
from flask_login import current_user, login_required

from app import calendar_service, due_items_service, project_service, vendor_quote_service
from app.maintenance_calc import due_bucket
from app.routes import main_bp

DEFAULT_LEAD_DAYS = 14


def _dashboard_item(due_item):
    return {
        'target_name': due_item.target_name,
        'target_url': url_for(due_item.target_endpoint, **due_item.target_kwargs),
        'kind': due_item.kind,
        'label': due_item.label,
        'next_due_at': due_item.next_due_at,
        'bucket': due_bucket(due_item.next_due_at, lead_days=DEFAULT_LEAD_DAYS),
    }


@main_bp.route('/')
@main_bp.route('/dashboard')
@login_required
def dashboard():
    items = [_dashboard_item(i) for i in due_items_service.household_due_items(current_user.household_id)]
    buckets = {
        'overdue': [i for i in items if i['bucket'] == 'overdue'],
        'due_soon': [i for i in items if i['bucket'] == 'due_soon'],
        'ok': [i for i in items if i['bucket'] == 'ok'],
    }
    for bucket_items in buckets.values():
        bucket_items.sort(key=lambda i: (i['next_due_at'] is None, i['next_due_at']))

    return render_template(
        'dashboard/dashboard.html', buckets=buckets,
        open_quote_groups=vendor_quote_service.open_quotes_by_job(current_user.household_id),
        active_projects=project_service.active_projects(current_user.household_id),
        current_stage=project_service.current_stage, next_stage=project_service.next_stage,
        calendar_connected=calendar_service.is_connected(current_user.household_id),
    )
