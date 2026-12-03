"""Google Calendar sync: mirror a household's due items as calendar events.

Scope and boundaries:
- Credentials (an OAuth refresh token + the target calendar id) live in
  AppSetting via app_settings_service — this is the only module that reads or
  writes them, and the only one that talks to the Google Calendar REST API.
- The OAuth *authorization* (getting that refresh token) happens in
  routes/calendar.py via Authlib; this module only stores/uses the result.
- `sync_now` owns its own transaction (it interleaves external API calls with
  CalendarEventLink writes and must persist the id mapping even mid-run);
  `store_credentials`/`set_calendar_id`/`disconnect` stage changes and leave the
  commit to the calling route, matching the rest of the app.

Hard failures (not connected, revoked token, API error) raise so the route can
tell the user; a per-item failure during sync is collected into the result
rather than aborting the whole run.
"""
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import quote

import requests
from flask import current_app

from app import app_settings_service, db
from app.due_items_service import KIND_LABELS, household_due_items
from app.models import CalendarEventLink

logger = logging.getLogger(__name__)

CALENDAR_SCOPE = 'https://www.googleapis.com/auth/calendar.events'
_TOKEN_URL = 'https://oauth2.googleapis.com/token'
_API_BASE = 'https://www.googleapis.com/calendar/v3'
_CREDS_KEY = 'google_calendar_credentials'
_CALENDAR_ID_KEY = 'google_calendar_id'
_DEFAULT_CALENDAR_ID = 'primary'
_TIMEOUT = 15


class CalendarNotConnected(Exception):
    """Raised when a household has no stored Google Calendar credentials."""


class CalendarSyncError(Exception):
    """A Google token/API failure, with a message safe to show the user."""


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    errors: list = field(default_factory=list)

    @property
    def total_changed(self):
        return self.created + self.updated + self.deleted


# --- Connection state & settings ----------------------------------------

def _load_creds(household_id):
    raw = app_settings_service.get(household_id, _CREDS_KEY)
    return json.loads(raw) if raw else None


def is_connected(household_id):
    creds = _load_creds(household_id)
    return bool(creds and creds.get('refresh_token'))


def calendar_id(household_id):
    return app_settings_service.get(household_id, _CALENDAR_ID_KEY) or _DEFAULT_CALENDAR_ID


def connection_info(household_id):
    """Display info for the settings page, or None if not connected."""
    creds = _load_creds(household_id)
    if not creds:
        return None
    return {
        'email': creds.get('email'),
        'connected_at': creds.get('connected_at'),
        'calendar_id': calendar_id(household_id),
    }


def store_credentials(household_id, token, email):
    """Persist the refresh token from an OAuth exchange. Does not commit.

    Google only returns a refresh_token on the first consent, so a re-connect
    that omits one keeps the existing token rather than wiping it.
    """
    refresh_token = token.get('refresh_token')
    if not refresh_token:
        existing = _load_creds(household_id) or {}
        refresh_token = existing.get('refresh_token')
    if not refresh_token:
        raise CalendarSyncError(
            'Google did not return a refresh token. Disconnect, then reconnect and '
            'grant calendar access when prompted.'
        )
    app_settings_service.set(household_id, _CREDS_KEY, json.dumps({
        'refresh_token': refresh_token,
        'email': email,
        'connected_at': datetime.utcnow().isoformat(timespec='seconds'),
    }))


def set_calendar_id(household_id, value):
    """Set the target calendar id (blank → 'primary'). Does not commit."""
    app_settings_service.set(household_id, _CALENDAR_ID_KEY, (value or '').strip() or _DEFAULT_CALENDAR_ID)


def disconnect(household_id):
    """Best-effort delete of synced events, then forget the connection.

    Does not commit (the route does). Event deletion is external and not
    transactional; a failure there is logged, not raised, so disconnect always
    clears local state.
    """
    creds = _load_creds(household_id)
    links = CalendarEventLink.query.filter_by(household_id=household_id).all()
    if creds and creds.get('refresh_token') and links:
        try:
            access_token = _access_token(creds['refresh_token'])
            cal_id = calendar_id(household_id)
            for link in links:
                _delete_event(access_token, cal_id, link.google_event_id)
        except (CalendarSyncError, requests.RequestException):
            logger.warning('Could not delete calendar events on disconnect', exc_info=True)
    for link in links:
        db.session.delete(link)
    app_settings_service.delete(household_id, _CREDS_KEY)
    app_settings_service.delete(household_id, _CALENDAR_ID_KEY)


# --- Sync ----------------------------------------------------------------

def sync_now(household_id, url_for_item):
    """Reconcile Google Calendar with the household's current due items.

    `url_for_item(due_item)` returns the absolute URL to link back to (the route
    supplies it so this module needs no request/routing knowledge). Commits.
    """
    creds = _load_creds(household_id)
    if not creds or not creds.get('refresh_token'):
        raise CalendarNotConnected()

    access_token = _access_token(creds['refresh_token'])
    cal_id = calendar_id(household_id)

    items = {i.item_key: i for i in household_due_items(household_id) if i.next_due_at is not None}
    links = {
        link.item_key: link
        for link in CalendarEventLink.query.filter_by(household_id=household_id).all()
    }
    result = SyncResult()

    for key, item in items.items():
        summary = _summary(item)
        body = _event_body(item, summary, url_for_item(item))
        link = links.get(key)
        try:
            if link is None:
                event_id = _create_event(access_token, cal_id, body)
                db.session.add(CalendarEventLink(
                    household_id=household_id, item_key=key, google_event_id=event_id,
                    synced_due_at=item.next_due_at, synced_summary=summary,
                ))
                result.created += 1
            elif link.synced_due_at != item.next_due_at or link.synced_summary != summary:
                link.google_event_id = _update_event(access_token, cal_id, link.google_event_id, body)
                link.synced_due_at = item.next_due_at
                link.synced_summary = summary
                result.updated += 1
        except requests.RequestException as exc:
            logger.warning('Calendar sync failed for %s', key, exc_info=True)
            result.errors.append(f'{item.target_name} — {item.label}: {exc}')

    for key, link in links.items():
        if key in items:
            continue
        try:
            _delete_event(access_token, cal_id, link.google_event_id)
        except requests.RequestException:
            logger.warning('Could not delete stale calendar event %s', link.google_event_id, exc_info=True)
        db.session.delete(link)
        result.deleted += 1

    db.session.commit()
    return result


def _summary(item):
    return f'{item.target_name}: {item.label}'


def _event_body(item, summary, url):
    due = item.next_due_at
    return {
        'summary': summary,
        'description': f'{KIND_LABELS.get(item.kind, "Maintenance")} due for {item.target_name}.\n\n{url}',
        'start': {'date': due.isoformat()},
        'end': {'date': (due + timedelta(days=1)).isoformat()},
        'transparency': 'transparent',
        'extendedProperties': {'private': {'homebase_item': item.item_key}},
    }


# --- Google API ----------------------------------------------------------

def _access_token(refresh_token):
    cfg = current_app.config
    try:
        resp = requests.post(_TOKEN_URL, data={
            'client_id': cfg['GOOGLE_CLIENT_ID'],
            'client_secret': cfg['GOOGLE_CLIENT_SECRET'],
            'refresh_token': refresh_token,
            'grant_type': 'refresh_token',
        }, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        raise CalendarSyncError(f'Could not reach Google to refresh access: {exc}') from exc
    if resp.status_code != 200:
        if resp.status_code == 400 and 'invalid_grant' in resp.text:
            raise CalendarSyncError(
                'Google access was revoked or expired. Disconnect and reconnect Google Calendar.'
            )
        raise CalendarSyncError(f'Google token refresh failed ({resp.status_code}).')
    return resp.json()['access_token']


def _events_url(cal_id, event_id=None):
    base = f'{_API_BASE}/calendars/{quote(cal_id, safe="")}/events'
    return f'{base}/{quote(event_id, safe="")}' if event_id else base


def _create_event(access_token, cal_id, body):
    resp = requests.post(
        _events_url(cal_id), headers=_auth(access_token), json=body, timeout=_TIMEOUT
    )
    _raise_for_api(resp, 'create')
    return resp.json()['id']


def _update_event(access_token, cal_id, event_id, body):
    resp = requests.put(
        _events_url(cal_id, event_id), headers=_auth(access_token), json=body, timeout=_TIMEOUT
    )
    # The event was deleted on Google's side — recreate it rather than failing.
    if resp.status_code in (404, 410):
        return _create_event(access_token, cal_id, body)
    _raise_for_api(resp, 'update')
    return resp.json()['id']


def _delete_event(access_token, cal_id, event_id):
    resp = requests.delete(
        _events_url(cal_id, event_id), headers=_auth(access_token), timeout=_TIMEOUT
    )
    # Already gone is success for our purposes.
    if resp.status_code not in (200, 204, 404, 410):
        _raise_for_api(resp, 'delete')


def _auth(access_token):
    return {'Authorization': f'Bearer {access_token}'}


def _raise_for_api(resp, action):
    if resp.status_code >= 400:
        raise CalendarSyncError(f'Google Calendar {action} failed ({resp.status_code}).')
