from urllib.parse import parse_qs, urlsplit

import pytest

from app import calendar_service, db

GOOGLE_METADATA = {
    'issuer': 'https://accounts.google.com',
    'authorization_endpoint': 'https://accounts.google.com/o/oauth2/v2/auth',
    'token_endpoint': 'https://oauth2.googleapis.com/token',
    'jwks_uri': 'https://www.googleapis.com/oauth2/v3/certs',
}


@pytest.fixture
def calendar_oauth(app, monkeypatch):
    client = app.extensions['google_calendar_oauth']
    monkeypatch.setattr(client, 'load_server_metadata', lambda: GOOGLE_METADATA)
    return client


class TestSettingsPage:
    def test_requires_login(self, client):
        assert client.get('/calendar').status_code == 302

    def test_shows_not_connected(self, logged_in_client):
        resp = logged_in_client.get('/calendar')
        assert resp.status_code == 200
        assert b'Not connected' in resp.data
        assert b'Connect Google Calendar' in resp.data

    def test_shows_connected(self, logged_in_client, user):
        calendar_service.store_credentials(user.household_id, {'refresh_token': 'r1'}, 'owner@example.com')
        db.session.commit()
        resp = logged_in_client.get('/calendar')
        assert b'Connected' in resp.data
        assert b'owner@example.com' in resp.data
        assert b'Sync now' in resp.data


class TestConnect:
    def test_redirects_to_google_with_calendar_scope_offline(self, logged_in_client, calendar_oauth):
        resp = logged_in_client.get('/calendar/connect')
        assert resp.status_code == 302
        params = parse_qs(urlsplit(resp.headers['Location']).query)
        assert 'https://www.googleapis.com/auth/calendar.events' in params['scope'][0]
        assert params['access_type'] == ['offline']
        assert params['prompt'] == ['consent']
        assert params['redirect_uri'] == ['http://localhost/calendar/callback']


class TestCallback:
    def test_stores_credentials(self, logged_in_client, user, calendar_oauth, monkeypatch):
        monkeypatch.setattr(
            calendar_oauth, 'authorize_access_token',
            lambda: {'refresh_token': 'r1', 'userinfo': {'email': 'owner@example.com'}},
        )
        resp = logged_in_client.get('/calendar/callback')
        assert resp.status_code == 302
        assert resp.headers['Location'].endswith('/calendar')
        assert calendar_service.is_connected(user.household_id) is True

    def test_missing_refresh_token_flashes_error(self, logged_in_client, user, calendar_oauth, monkeypatch):
        monkeypatch.setattr(
            calendar_oauth, 'authorize_access_token',
            lambda: {'userinfo': {'email': 'owner@example.com'}},
        )
        resp = logged_in_client.get('/calendar/callback', follow_redirects=True)
        assert b'did not return a refresh token' in resp.data
        assert calendar_service.is_connected(user.household_id) is False


class TestSettingsUpdate:
    def test_saves_calendar_id(self, logged_in_client, user):
        resp = logged_in_client.post('/calendar/settings', data={'calendar_id': 'work@group.calendar.google.com'})
        assert resp.status_code == 302
        assert calendar_service.calendar_id(user.household_id) == 'work@group.calendar.google.com'


class TestSync:
    def test_sync_not_connected_warns(self, logged_in_client):
        resp = logged_in_client.post('/calendar/sync', follow_redirects=True)
        assert b'Connect Google Calendar first' in resp.data

    def test_sync_reports_counts(self, logged_in_client, user, monkeypatch):
        calendar_service.store_credentials(user.household_id, {'refresh_token': 'r1'}, 'owner@example.com')
        db.session.commit()
        monkeypatch.setattr(
            calendar_service, 'sync_now',
            lambda household_id, url_for_item: calendar_service.SyncResult(created=2, updated=1),
        )
        resp = logged_in_client.post('/calendar/sync', follow_redirects=True)
        assert b'2 added' in resp.data and b'1 updated' in resp.data

    def test_sync_error_flashes_message(self, logged_in_client, user, monkeypatch):
        calendar_service.store_credentials(user.household_id, {'refresh_token': 'r1'}, 'owner@example.com')
        db.session.commit()

        def _raise(household_id, url_for_item):
            raise calendar_service.CalendarSyncError('Google access was revoked.')

        monkeypatch.setattr(calendar_service, 'sync_now', _raise)
        resp = logged_in_client.post('/calendar/sync', follow_redirects=True)
        assert b'Google access was revoked.' in resp.data


class TestDisconnect:
    def test_disconnect_clears_connection(self, logged_in_client, user):
        calendar_service.store_credentials(user.household_id, {'refresh_token': 'r1'}, 'owner@example.com')
        db.session.commit()
        resp = logged_in_client.post('/calendar/disconnect')
        assert resp.status_code == 302
        assert calendar_service.is_connected(user.household_id) is False
