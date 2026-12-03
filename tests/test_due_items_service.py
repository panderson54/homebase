from datetime import date, timedelta

from app import due_items_service
from app.models import Appliance, Consumable, MaintenanceTask, Zone


def _item_by_key(items, key):
    return next((i for i in items if i.item_key == key), None)


class TestHouseholdDueItems:
    def test_enumerates_appliance_items_with_stable_keys(self, app, db, household):
        appliance = Appliance(
            household_id=household.id, name='Furnace', category='furnace',
            pro_service_interval_value=1, pro_service_interval_unit='years',
            install_date=date.today() - timedelta(days=400),
        )
        db.session.add(appliance)
        db.session.commit()
        task = MaintenanceTask(
            appliance_id=appliance.id, title='Check filter', frequency_value=1,
            frequency_unit='months', next_due_at=date.today(),
        )
        consumable = Consumable(
            appliance_id=appliance.id, name='Filter', frequency_value=3,
            frequency_unit='months', next_due_at=date.today() + timedelta(days=10),
        )
        db.session.add_all([task, consumable])
        db.session.commit()

        items = due_items_service.household_due_items(household.id)
        keys = {i.item_key for i in items}
        assert keys == {
            f'maintenance:{task.id}',
            f'consumable:{consumable.id}',
            f'pro_service_appliance:{appliance.id}',
        }
        maint = _item_by_key(items, f'maintenance:{task.id}')
        assert maint.kind == 'maintenance'
        assert maint.target_name == 'Furnace'
        assert maint.target_endpoint == 'main.appliance_detail'
        assert maint.target_kwargs == {'appliance_id': appliance.id}
        assert maint.label == 'Check filter'

    def test_inactive_maintenance_task_excluded(self, app, db, household):
        appliance = Appliance(household_id=household.id, name='Fridge', category='refrigerator')
        db.session.add(appliance)
        db.session.commit()
        db.session.add(MaintenanceTask(
            appliance_id=appliance.id, title='Inactive', frequency_value=1,
            frequency_unit='months', next_due_at=date.today(), active=False,
        ))
        db.session.commit()
        assert due_items_service.household_due_items(household.id) == []

    def test_consumable_without_due_date_is_included(self, app, db, household):
        """The dashboard filters None-due items by bucket; the enumerator keeps
        them so both callers see the same universe (sync skips None itself)."""
        appliance = Appliance(household_id=household.id, name='AC', category='ac')
        db.session.add(appliance)
        db.session.commit()
        c = Consumable(appliance_id=appliance.id, name='No-schedule filter')
        db.session.add(c)
        db.session.commit()
        item = _item_by_key(due_items_service.household_due_items(household.id), f'consumable:{c.id}')
        assert item is not None and item.next_due_at is None

    def test_pro_service_without_interval_absent(self, app, db, household):
        appliance = Appliance(household_id=household.id, name='Dryer', category='dryer')
        db.session.add(appliance)
        db.session.commit()
        assert due_items_service.household_due_items(household.id) == []

    def test_zone_items(self, app, db, household):
        zone = Zone(
            household_id=household.id, name='Roof',
            pro_service_interval_value=1, pro_service_interval_unit='years',
        )
        db.session.add(zone)
        db.session.commit()
        task = MaintenanceTask(
            zone_id=zone.id, title='Clear gutters', frequency_value=6,
            frequency_unit='months', next_due_at=date.today(),
        )
        db.session.add(task)
        db.session.commit()
        items = due_items_service.household_due_items(household.id)
        keys = {i.item_key for i in items}
        assert keys == {f'maintenance:{task.id}', f'pro_service_zone:{zone.id}'}
        zone_pro = _item_by_key(items, f'pro_service_zone:{zone.id}')
        assert zone_pro.target_endpoint == 'main.zone_detail'
        assert zone_pro.target_kwargs == {'zone_id': zone.id}

    def test_archived_appliance_excluded(self, app, db, household):
        from app.models import ApplianceStatus
        appliance = Appliance(
            household_id=household.id, name='Old', category='furnace',
            status=ApplianceStatus.archived,
            pro_service_interval_value=1, pro_service_interval_unit='years',
            install_date=date.today() - timedelta(days=400),
        )
        db.session.add(appliance)
        db.session.commit()
        assert due_items_service.household_due_items(household.id) == []
