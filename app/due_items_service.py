"""Enumerates a household's due items (maintenance tasks, consumables, and
professional service, for both appliances and zones) in one place, so the
dashboard and the Google Calendar sync agree on exactly what's tracked.

Each item carries a stable `item_key` identity (used by calendar_service to map
it to a Google Calendar event) and the endpoint/kwargs for the page it links to
— URL building is left to callers so this stays free of request context.
"""
from dataclasses import dataclass, field
from datetime import date

from app.models import Appliance, ApplianceStatus, Zone

# Shown in event descriptions / dashboard labels, keyed by DueItem.kind.
KIND_LABELS = {
    'maintenance': 'Maintenance',
    'consumable': 'Consumable replacement',
    'pro_service': 'Professional service',
}


@dataclass(frozen=True)
class DueItem:
    kind: str                 # 'maintenance' | 'consumable' | 'pro_service'
    item_key: str             # stable per-household identity, e.g. 'maintenance:12'
    target_name: str          # the owning appliance/zone name
    target_endpoint: str      # Flask endpoint for the item's page
    target_kwargs: dict       # kwargs for url_for(target_endpoint, **target_kwargs)
    label: str                # the task/consumable/"Professional service" label
    next_due_at: date | None = field(default=None)


def household_due_items(household_id):
    """All tracked due items for a household, in appliance-then-zone order.

    Includes items whose next_due_at is None (the dashboard filters those out by
    bucket; calendar sync skips them) so both callers see the same universe.
    """
    items = []
    appliances = Appliance.query.filter_by(
        household_id=household_id, status=ApplianceStatus.active
    ).all()
    for appliance in appliances:
        items.extend(_appliance_items(appliance))
    zones = Zone.query.filter_by(household_id=household_id).all()
    for zone in zones:
        items.extend(_zone_items(zone))
    return items


def _appliance_items(appliance):
    kwargs = {'appliance_id': appliance.id}
    items = [
        DueItem('maintenance', f'maintenance:{task.id}', appliance.name,
                'main.appliance_detail', kwargs, task.title, task.next_due_at)
        for task in appliance.maintenance_tasks if task.active
    ]
    items += [
        DueItem('consumable', f'consumable:{c.id}', appliance.name,
                'main.appliance_detail', kwargs, c.name, c.next_due_at)
        for c in appliance.consumables
    ]
    if appliance.pro_service_next_due is not None:
        items.append(DueItem(
            'pro_service', f'pro_service_appliance:{appliance.id}', appliance.name,
            'main.appliance_detail', kwargs, 'Professional service', appliance.pro_service_next_due,
        ))
    return items


def _zone_items(zone):
    kwargs = {'zone_id': zone.id}
    items = [
        DueItem('maintenance', f'maintenance:{task.id}', zone.name,
                'main.zone_detail', kwargs, task.title, task.next_due_at)
        for task in zone.maintenance_tasks if task.active
    ]
    if zone.pro_service_next_due is not None:
        items.append(DueItem(
            'pro_service', f'pro_service_zone:{zone.id}', zone.name,
            'main.zone_detail', kwargs, 'Professional service', zone.pro_service_next_due,
        ))
    return items
