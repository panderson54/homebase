from datetime import date, timedelta

import pytest
import requests

from app import calendar_service, db
from app.models import Appliance, CalendarEventLink, MaintenanceTask


@pytest.fixture
def connected(app, household, monkeypatch):
    """Store credentials and stub the Google token exchange."""
    calendar_service.store_credentials(household.id, {'refresh_token': 'r1'}, 'owner@example.com')
    db.session.commit()
    monkeypatch.setattr(calendar_service, '_access_token', lambda refresh_token: 'access-tok')
    return household


@pytest.fixture
def recorder(monkeypatch):
    """Record create/update/delete calls instead of hitting Google."""
    calls = {'create': [], 'update': [], 'delete': []}
    counter = {'n': 0}

    def _create(access_token, cal_id, body):
        counter['n'] += 1
        event_id = f'evt-{counter["n"]}'
        calls['create'].append((cal_id, event_id, body))
        return event_id

    def _update(access_token, cal_id, event_id, body):
        calls['update'].append((cal_id, event_id, body))
        return event_id

    def _delete(access_token, cal_id, event_id):
        calls['delete'].append((cal_id, event_id))

    monkeypatch.setattr(calendar_service, '_create_event', _create)
    monkeypatch.setattr(calendar_service, '_update_event', _update)
    monkeypatch.setattr(calendar_service, '_delete_event', _delete)
    return calls


def _appliance_with_task(household, due=None):
    appliance = Appliance(household_id=household.id, name='Furnace', category='furnace')
    db.session.add(appliance)
    db.session.commit()
    task = MaintenanceTask(
        appliance_id=appliance.id, title='Check filter', frequency_value=1,
        frequency_unit='months', next_due_at=due or date.today(),
    )
    db.session.add(task)
    db.session.commit()
    return appliance, task


def _url(item):
    return f'https://example.test/item/{item.item_key}'


class TestConnectionState:
    def test_not_connected_initially(self, app, household):
        assert calendar_service.is_connected(household.id) is False
        assert calendar_service.connection_info(household.id) is None

    def test_default_calendar_id_is_primary(self, app, household):
        assert calendar_service.calendar_id(household.id) == 'primary'

    def test_store_and_read_connection(self, app, household):
        calendar_service.store_credentials(household.id, {'refresh_token': 'r1'}, 'owner@example.com')
        db.session.commit()
        assert calendar_service.is_connected(household.id) is True
        info = calendar_service.connection_info(household.id)
        assert info['email'] == 'owner@example.com'
        assert info['calendar_id'] == 'primary'

    def test_reconnect_without_refresh_token_keeps_existing(self, app, household):
        calendar_service.store_credentials(household.id, {'refresh_token': 'r1'}, 'owner@example.com')
        db.session.commit()
        calendar_service.store_credentials(household.id, {}, 'owner@example.com')
        db.session.commit()
        assert calendar_service.is_connected(household.id) is True

    def test_first_connect_without_refresh_token_errors(self, app, household):
        with pytest.raises(calendar_service.CalendarSyncError):
            calendar_service.store_credentials(household.id, {}, 'owner@example.com')

    def test_set_calendar_id_blank_falls_back_to_primary(self, app, household):
        calendar_service.set_calendar_id(household.id, 'work@group.calendar.google.com')
        db.session.commit()
        assert calendar_service.calendar_id(household.id) == 'work@group.calendar.google.com'
        calendar_service.set_calendar_id(household.id, '')
        db.session.commit()
        assert calendar_service.calendar_id(household.id) == 'primary'


class TestSyncNow:
    def test_raises_when_not_connected(self, app, household):
        with pytest.raises(calendar_service.CalendarNotConnected):
            calendar_service.sync_now(household.id, _url)

    def test_creates_event_and_mapping(self, connected, recorder):
        _appliance_with_task(connected)
        result = calendar_service.sync_now(connected.id, _url)
        assert (result.created, result.updated, result.deleted) == (1, 0, 0)
        assert len(recorder['create']) == 1
        link = CalendarEventLink.query.filter_by(household_id=connected.id).one()
        assert link.google_event_id == 'evt-1'
        assert link.synced_due_at == date.today()

    def test_second_sync_unchanged_is_noop(self, connected, recorder):
        _appliance_with_task(connected)
        calendar_service.sync_now(connected.id, _url)
        result = calendar_service.sync_now(connected.id, _url)
        assert (result.created, result.updated, result.deleted) == (0, 0, 0)
        assert len(recorder['create']) == 1
        assert recorder['update'] == []

    def test_due_date_change_updates_event(self, connected, recorder):
        _appliance, task = _appliance_with_task(connected)
        calendar_service.sync_now(connected.id, _url)
        task.next_due_at = date.today() + timedelta(days=30)
        db.session.commit()
        result = calendar_service.sync_now(connected.id, _url)
        assert result.updated == 1
        assert len(recorder['update']) == 1
        link = CalendarEventLink.query.filter_by(household_id=connected.id).one()
        assert link.synced_due_at == date.today() + timedelta(days=30)

    def test_removed_item_deletes_event_and_mapping(self, connected, recorder):
        _appliance, task = _appliance_with_task(connected)
        calendar_service.sync_now(connected.id, _url)
        db.session.delete(task)
        db.session.commit()
        result = calendar_service.sync_now(connected.id, _url)
        assert result.deleted == 1
        assert recorder['delete'] == [('primary', 'evt-1')]
        assert CalendarEventLink.query.filter_by(household_id=connected.id).count() == 0

    def test_item_without_due_date_is_skipped(self, connected, recorder):
        appliance = Appliance(household_id=connected.id, name='AC', category='ac')
        db.session.add(appliance)
        db.session.commit()
        db.session.add(MaintenanceTask(
            appliance_id=appliance.id, title='No schedule', frequency_value=1,
            frequency_unit='months', next_due_at=None,
        ))
        db.session.commit()
        result = calendar_service.sync_now(connected.id, _url)
        assert (result.created, result.updated, result.deleted) == (0, 0, 0)

    def test_per_item_api_failure_collected_not_raised(self, connected, monkeypatch):
        _appliance_with_task(connected)

        def _boom(access_token, cal_id, body):
            raise requests.ConnectionError('network down')

        monkeypatch.setattr(calendar_service, '_create_event', _boom)
        result = calendar_service.sync_now(connected.id, _url)
        assert result.created == 0
        assert len(result.errors) == 1


class TestDisconnect:
    def test_clears_credentials_and_links(self, connected, recorder):
        _appliance_with_task(connected)
        calendar_service.sync_now(connected.id, _url)
        calendar_service.disconnect(connected.id)
        db.session.commit()
        assert calendar_service.is_connected(connected.id) is False
        assert CalendarEventLink.query.filter_by(household_id=connected.id).count() == 0
        assert recorder['delete'] == [('primary', 'evt-1')]


class TestAccessToken:
    def test_invalid_grant_maps_to_reconnect_message(self, app, monkeypatch):
        class _Resp:
            status_code = 400
            text = '{"error": "invalid_grant"}'

        monkeypatch.setattr(calendar_service.requests, 'post', lambda *a, **k: _Resp())
        with pytest.raises(calendar_service.CalendarSyncError, match='revoked'):
            calendar_service._access_token('r1')

    def test_success_returns_access_token(self, app, monkeypatch):
        class _Resp:
            status_code = 200

            def json(self):
                return {'access_token': 'the-token'}

        monkeypatch.setattr(calendar_service.requests, 'post', lambda *a, **k: _Resp())
        assert calendar_service._access_token('r1') == 'the-token'
