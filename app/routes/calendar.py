"""Google Calendar connection + sync settings (/calendar).

HTTP only: OAuth hand-off and form parsing here; all credential handling, the
Google API, and the sync itself live in calendar_service.
"""
import logging
from urllib.parse import urlsplit, urlunsplit

from authlib.integrations.base_client import OAuthError
from flask import current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app import calendar_service, db
from app.routes import main_bp

logger = logging.getLogger(__name__)


def _calendar_redirect_uri():
    """The /calendar/callback URL Google must redirect back to.

    Behind a TLS-terminating proxy, url_for(_external=True) would build an
    http:// URL Google rejects, so in production we reuse the configured
    sign-in redirect's scheme+host and just swap the path (one less env var to
    set, and it must be registered as an authorized redirect URI either way)."""
    configured = current_app.config.get('GOOGLE_REDIRECT_URI')
    if configured:
        parts = urlsplit(configured)
        return urlunsplit((parts.scheme, parts.netloc, '/calendar/callback', '', ''))
    return url_for('main.calendar_callback', _external=True)


@main_bp.route('/calendar')
@login_required
def calendar_settings():
    return render_template(
        'calendar/settings.html',
        connection=calendar_service.connection_info(current_user.household_id),
    )


@main_bp.route('/calendar/connect')
@login_required
def calendar_connect():
    client = current_app.extensions['google_calendar_oauth']
    # access_type=offline + prompt=consent so Google returns a refresh token
    # (it otherwise omits it on repeat authorizations).
    return client.authorize_redirect(
        _calendar_redirect_uri(), access_type='offline', prompt='consent',
    )


@main_bp.route('/calendar/callback')
@login_required
def calendar_callback():
    client = current_app.extensions['google_calendar_oauth']
    try:
        token = client.authorize_access_token()
    except OAuthError as e:
        logger.warning('Google Calendar authorization failed: %s', e.error)
        flash('Google Calendar connection failed. Please try again.', 'danger')
        return redirect(url_for('main.calendar_settings'))

    email = (token.get('userinfo') or {}).get('email')
    try:
        calendar_service.store_credentials(current_user.household_id, token, email)
    except calendar_service.CalendarSyncError as e:
        flash(str(e), 'danger')
        return redirect(url_for('main.calendar_settings'))
    db.session.commit()
    flash('Google Calendar connected.', 'success')
    return redirect(url_for('main.calendar_settings'))


@main_bp.route('/calendar/settings', methods=['POST'])
@login_required
def calendar_update_settings():
    calendar_service.set_calendar_id(current_user.household_id, request.form.get('calendar_id', ''))
    db.session.commit()
    flash('Calendar settings saved.', 'success')
    return redirect(url_for('main.calendar_settings'))


@main_bp.route('/calendar/sync', methods=['POST'])
@login_required
def calendar_sync():
    def abs_url(item):
        return url_for(item.target_endpoint, _external=True, **item.target_kwargs)

    try:
        result = calendar_service.sync_now(current_user.household_id, abs_url)
    except calendar_service.CalendarNotConnected:
        flash('Connect Google Calendar first.', 'warning')
        return redirect(url_for('main.calendar_settings'))
    except calendar_service.CalendarSyncError as e:
        flash(str(e), 'danger')
        return redirect(url_for('main.calendar_settings'))

    if result.total_changed:
        flash(
            f'Calendar synced: {result.created} added, {result.updated} updated, '
            f'{result.deleted} removed.', 'success',
        )
    else:
        flash('Calendar already up to date.', 'info')
    for err in result.errors:
        flash(f'Skipped: {err}', 'warning')
    return redirect(url_for('main.calendar_settings'))


@main_bp.route('/calendar/disconnect', methods=['POST'])
@login_required
def calendar_disconnect():
    calendar_service.disconnect(current_user.household_id)
    db.session.commit()
    flash('Google Calendar disconnected.', 'success')
    return redirect(url_for('main.calendar_settings'))
