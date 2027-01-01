"""Owner notification controls and saved-own-credential test actions.

The adapter keeps Flask application helpers out of this module. Its callbacks
are require_owner, require_csrf, current_account_session, actor, settings_store,
core_store, db, collections, csrf_token, log_activity, send_email_test and
send_push_test. It also supplies connections and quiet_seconds. Sender callbacks
accept only a freshly read saved address or Credentials object, and send the
application's fixed test notification. Neither accepts request form data.
"""
from contextlib import closing
from datetime import datetime, timezone
import math
import os
import re
import sqlite3
import time

from flask import redirect, render_template, request, session

from notification_settings import CHANNELS
import notifications
import pushover


TEST_KINDS = {'email': 'email', 'pushover': 'notification', **{key: key for key in CHANNELS}}
EVENT_LABELS = {
    notifications.ADDED: 'Leaving summaries',
    notifications.REMINDER: 'Seven-day reminders',
    notifications.KEEP_EXPIRING: '3-day Keep reminders',
    notifications.KEEP_EXPIRED: 'My Keeps expired',
    'CONNECTION_FAILED': 'Connection failures',
    'CONNECTION_RESTORED': 'Connection recovery',
    'JOB_FAILED': 'Job failures',
    'JOB_RESTORED': 'Job recovery',
    'UPDATE_AVAILABLE': 'Keep updates',
}
PUSH_LABELS = {**EVENT_LABELS, **notifications.KEEP_LABELS, **notifications.EXPIRY_LABELS}
COLLECTION_ERRORS = {
    'keep': 'Select at least one collection to receive Keep activity notifications.',
    'media': 'Select at least one collection to receive library activity notifications.',
}
PUSH_GROUPS = {
    'Library activity': {k: v for k, v in EVENT_LABELS.items() if k in notifications.MEDIA_EVENTS},
    'Keep activity': notifications.KEEP_LABELS,
    'Temporary Keeps': notifications.EXPIRY_LABELS,
    'System': {k: v for k, v in EVENT_LABELS.items() if k in notifications.OPERATIONAL_EVENTS},
}
NOTICES = {
    'recipient': 'Recipient settings saved.',
    'subscriptions': 'Email collection preferences saved.',
}
STATE_LABELS = {
    'pending': ('Pending', 'neutral'), 'reserved': ('Sending', 'neutral'),
    'sending': ('Sending', 'neutral'), 'accepted': ('Sent', 'success'),
    'retry': ('Waiting to retry', 'neutral'), 'rejected': ('Delivery failed', 'error'),
    'review': ('Delivery needs review', 'warning'), 'cancelled': ('Discarded', 'neutral'),
}
SEND_LABELS = {
    'accepted': 'Last sent', 'rejected': 'Last send failed', 'review': 'Last send unconfirmed',
    'sending': 'Sending since', 'retry': 'Waiting to retry · Last attempt',
    'pending': 'Retry queued · Last attempt',
}
DELIVERY_EXPLANATIONS = {
    'email_uncertain': 'The mail server did not confirm delivery.',
    'response_uncertain': 'The provider did not confirm delivery.',
    'configuration': 'Check the provider settings in Notifications.',
    'connect_failed': 'Keep could not reach the provider.',
    'quota': 'The provider’s delivery limit was reached.',
    'worker_interrupted': 'Delivery was interrupted before confirmation.',
    'rejected': 'The provider declined the notification.',
    'preparation_failed': 'Keep could not prepare this notification.',
    'preferences_changed': 'Notification preferences changed.'
}
STORAGE_ERROR = 'Keep could not read notification settings. Try again shortly.'
ACCESS_ERROR = 'Your account is unavailable. Sign in again.'
TEST_ID = re.compile(r'[0-9a-f]{32}\Z')


class Routes:
    def __init__(self, app, adapter):
        self.app, self.adapter = app, adapter

    def now(self):
        return getattr(self.adapter, 'now', time.time)()

    def _response(self, value, status=200):
        response = self.app.make_response((value, status))
        response.headers['Cache-Control'] = 'no-store'
        return response

    def _guard(self, *, owner=False, csrf=False):
        try:
            if not self.adapter.current_account_session():
                return self._response(ACCESS_ERROR, 403)
        except (sqlite3.Error, OSError):
            return self._response(STORAGE_ERROR, 503)
        if owner:
            denied = self.adapter.require_owner()
            if denied:
                response = self.app.make_response(denied)
                response.headers['Cache-Control'] = 'no-store'
                return response
            try:
                view = self._settings().preferences_view(self.adapter.actor(), available_collections=())
                if not view['owner_events_available']:
                    return self._response('Only the Keep owner can manage notifications.', 403)
            except PermissionError:
                return self._response(ACCESS_ERROR, 403)
            except (sqlite3.Error, OSError, ValueError):
                return self._response(STORAGE_ERROR, 503)
        if csrf:
            denied = self.adapter.require_csrf()
            if denied:
                response = self.app.make_response(denied)
                response.headers['Cache-Control'] = 'no-store'
                return response
        return None

    def _settings(self, *, initialize=False):
        return self.adapter.settings_store(initialize=initialize)

    def _core(self, *, read_only=True):
        return self.adapter.core_store(read_only=read_only)

    def _redirect(self, message, *, provider=''):
        session['notifications_notice'] = message
        if provider in notifications.PROVIDERS:
            session['notifications_open_provider'] = provider
        else:
            session.pop('notifications_open_provider', None)
        response = redirect('/settings/notifications', code=303)
        response.headers['Cache-Control'] = 'no-store'
        return response

    def _when(self, value):
        if type(value) not in (int, float) or not math.isfinite(value):
            return 'Not attempted'
        try:
            moment = datetime.fromtimestamp(value, timezone.utc)
        except (ValueError, OSError, OverflowError):
            return 'Unknown'
        return moment.strftime('%Y-%m-%d %H:%M UTC')

    def _test_available(self, settings, actor, kind, configured, **scope):
        if not configured:
            return False, 'Save the required notification settings first.'
        view = settings.test_availability(actor, kind, now=self.now(), **scope)
        return view['can_test'], {
            'unconfigured': 'Save the required notification settings first.',
            'review': 'A previous test delivery needs review.',
            'cooldown': 'Wait briefly before testing again.',
            'quota': 'Delivery is temporarily limited. Try again later.',
            'busy': 'A notification test is already running.',
        }.get(view['state'], '')

    def _email_installation(self, settings, actor):
        connections = self.adapter.connections
        enabled = connections.get('EMAIL_ENABLED', 'false') == 'true'
        configured = bool(connections.get('SMTP_HOST') and connections.get('SMTP_FROM'))
        address = settings.email_test_recipient(actor)
        available, reason = self._test_available(settings, actor, 'email', enabled and configured and bool(address))
        if not enabled:
            reason = 'Enable email notifications before testing.'
        elif not configured:
            reason = 'Save an SMTP host and sender email address before testing.'
        elif not address:
            reason = 'Set up email notifications in Preferences before sending a test.'
        return {'enabled': enabled, 'configured': configured,
                'managed': 'EMAIL_ENABLED' in os.environ,
                'can_test': available, 'test_reason': reason}

    def preferences_context(self, email_address=''):
        """Email choices for full-page and fragment Preferences rendering."""
        settings, actor = self._settings(), self.adapter.actor()
        with closing(self.adapter.db()) as db:
            profile, owner = settings.validate_actor(actor, db)
            own_address = (profile.get('email') or '').strip().casefold()
            email_events = (settings.email_event_preferences(email_address, db=db)['events']
                            if own_address and own_address == (email_address or '').strip().casefold()
                            else notifications.MEDIA_EVENTS)
        allowed = notifications.EVENTS if owner and actor.owner else notifications.PERSONAL_EVENTS
        return {'email_events': set(email_events & allowed),
                'event_labels': {key: label for key, label in EVENT_LABELS.items() if key in allowed}}

    def pushover_context(self):
        """Saved owner delivery settings, shown only in Admin Notifications."""
        settings, actor = self._settings(), self.adapter.actor()
        collections = self.adapter.collections()
        view = settings.preferences_view(actor, available_collections=collections)
        tests = settings.test_views(actor)
        installation = settings.installation_view()
        if installation['configuration_error']:
            view['can_test'], view['test_reason'] = False, 'Pushover is unavailable. Check the provider settings.'
        else:
            view['can_test'], view['test_reason'] = self._test_available(
                settings, actor, 'notification', view['configured'] and installation['configured'])
        reviews = [self._test_row(row, actor.user_id) for row in tests
                   if row['kind'] == 'notification' and (row['state'] == 'review' or
                       row['state'] == 'reserved' and self.now() - row['reserved_at'] > pushover.REQUEST_BUDGET + 30)]
        return {'push_preferences': view, 'event_labels': EVENT_LABELS, 'test_reviews': reviews}

    def _delivery_rows(self, profiles, actor, *, activity=False, review=False,
                       categories=(), search='', match_activity=None):
        names = {row['plex_id']: row['display_name'] or row['full_name'] or row['plex_username'] or 'Keep user'
                 for row in profiles}

        channels = self._settings().channel_views(actor, ())
        labels = {(key, c['id']): c['name'] for key in channels for c in channels[key]}
        active = {(key, c['id']): c['generation'] for key in channels for c in channels[key] if c['enabled']}

        def destination(provider, recipient):
            if provider in CHANNELS:
                return labels.get((provider, recipient), 'Removed ' + CHANNELS[provider].UNIT)
            if recipient == 'legacy-held':
                return 'Legacy email delivery'
            return names.get(recipient, 'Former user') if provider == 'pushover' else recipient

        def explanation(state, error_code):
            if error_code in DELIVERY_EXPLANATIONS:
                return DELIVERY_EXPLANATIONS[error_code]
            if state == 'rejected':
                return 'Delivery failed.'
            return 'Keep couldn’t confirm delivery.' if state == 'review' else ''

        def match_delivery(provider, recipient, kind, state, test, error_code):
            # Match visible fields only. Test destinations, internal IDs and
            # provider credentials must never become searchable.
            push = provider == 'pushover' or (test and provider != 'email')
            fields = (CHANNELS[provider].TITLE if provider in CHANNELS else 'Pushover' if push else 'Email',
                      'Your account' if test and provider not in CHANNELS else destination(provider, recipient),
                      'Test notification' if test else PUSH_LABELS.get(kind, 'Leaving summary'),
                      'Needs review' if state in ('review', 'rejected') else STATE_LABELS.get(state, STATE_LABELS['review'])[0],
                      explanation(state, error_code))
            return any(search in field.casefold() for field in fields)

        rows = []
        records, cursor = self._core().history(actor.user_id, request.args.get('before'),
                                               activity=activity, review=review, now=self.now(),
                                               categories=categories, match_activity=match_activity,
                                               match_delivery=match_delivery if search else None)
        for row in records:
            if row['test'] == 2:
                rows.append(dict(id=row['seq'], actor_name=row['actor_name'], description=row['description'],
                                 occurred_at=row['occurred_at'], action=row['action'], actor_id=row['actor_id']))
                continue
            if row['test']:
                test = self._test_row(dict(id=row['batch_id'], kind=row['provider'], state=row['state'],
                                           request_id=row['request_id'], reserved_at=row['last_attempt'],
                                           finished_at=row['accepted_at']), actor.user_id)
                if row['provider'] in CHANNELS:
                    test['destination'] = destination(row['provider'], row['destination_id'])
                test['stamp'] = row['stamp']
                test['explanation'] = explanation('review' if test['review_needed'] else row['state'], None)
                rows.append(test)
                continue
            label, tone = STATE_LABELS.get(row['state'], STATE_LABELS['review'])
            when = row['accepted_at'] or row['last_attempt'] or row['stamp']
            rows.append({'batch_id': row['batch_id'], 'provider': row['provider'],
                         'destination_id': row['destination_id'],
                         'destination': destination(row['provider'], row['destination_id']),
                         'label': label, 'tone': tone, 'stamp': row['stamp'],
                         'when': self._when(when), 'when_at': when,
                         'explanation': explanation(row['state'], row['error_code']),
                         'event_label': PUSH_LABELS.get(row['event_kind'], 'Leaving summary'),
                         'review_needed': row['state'] in ('review', 'rejected'),
                         'can_retry': (active.get((row['provider'], row['destination_id'])) == row['channel_generation']
                                       if row['provider'] in CHANNELS else row['destination_id'] != 'legacy-held'),
                         'request_id': row['request_id']})
        return rows, cursor

    def _test_row(self, row, user_id):
        state = row['state']
        if state == 'reserved' and self.now() - row['reserved_at'] > pushover.REQUEST_BUDGET + 30:
            state = 'review'
        label, tone = STATE_LABELS.get(state, STATE_LABELS['review'])
        when = row['finished_at'] or row['reserved_at']
        return {'batch_id': 'test:' + row['id'], 'provider': 'pushover' if row['kind'] == 'notification' else row['kind'],
                'destination_id': user_id, 'destination': 'Your account', 'label': label, 'tone': tone,
                'when': self._when(when), 'when_at': when, 'event_label': 'Test notification',
                'review_needed': state == 'review', 'can_retry': False, 'request_id': row['request_id']}

    def render_page(self, *, error=None, status=200, expanded_provider='', expanded_recipient='', new_recipient_email='',
                    push_draft=None, collection_error=None, channel_draft=None):
        denied = self._guard(owner=True)
        if denied:
            return denied
        try:
            settings, actor = self._settings(), self.adapter.actor()
            context = dict(fields=self.adapter.email_fields(), url_parts={}, setup_pending=self.adapter.setup_pending())
            push = self.pushover_context()
            channels = settings.channel_views(actor, self.adapter.collections())
            providers = {}
            for key, module in CHANNELS.items():
                saved = channels[key]
                for channel in saved:
                    if channel['enabled']:
                        channel['can_test'], channel['test_reason'] = self._test_available(
                            settings, actor, key, True, channel_id=channel['id'])
                providers[key] = dict(title=module.TITLE, unit=module.UNIT, description=module.DESCRIPTION,
                                      enabled=any(c['enabled'] for c in saved), configured=bool(saved), channels=saved)
            context.update(channel_providers=providers, channel_draft=channel_draft,
                           open_channel=session.pop('notification_open_channel', None),
                           new_channel=dict(id='', name='', enabled=True, events=notifications.MEDIA_EVENTS,
                                            collections=set(), include_names=False))
            context.update(push, push_form=push_draft or push['push_preferences'],
                           collection_errors=COLLECTION_ERRORS, collection_error=collection_error,
                           keep_events=notifications.KEEP_COLLECTION_EVENTS, media_events=notifications.MEDIA_EVENTS,
                           push_groups=PUSH_GROUPS, include_own=notifications.INCLUDE_OWN,
                           latest_sends=self._core().latest_sends(), send_labels=SEND_LABELS,
                           pushover_installation=settings.installation_view(), owner_push=push['push_preferences'],
                           recovery=self.adapter.recovery_context() if hasattr(self.adapter, 'recovery_context') else None,
                           email_installation=self._email_installation(settings, actor))
        except PermissionError:
            return self._response(ACCESS_ERROR, 403)
        except (sqlite3.Error, OSError, ValueError):
            return self._response(STORAGE_ERROR, 503)
        notice = session.pop('notifications_notice', None) or NOTICES.get(session.pop('settings_notice', None))
        saved_provider = session.pop('notifications_open_provider', '')
        expanded_provider = expanded_provider or request.args.get('provider') or saved_provider
        if expanded_provider not in notifications.PROVIDERS:
            expanded_provider = ''
        context.update(section='notifications', admin_active_path='/settings/notifications',
                       collections=self.adapter.collections(), csrf_token=self.adapter.csrf_token(),
                       notice=notice if not error else None,
                       settings_error=error or session.pop('settings_error', None),
                       settings_error_email=session.pop('settings_error_email', ''),
                       expanded_provider=expanded_provider,
                       expanded_recipient=expanded_recipient, new_recipient_email=new_recipient_email)
        return self._response(render_template('notifications.html', **context), status)

    def legacy_email_redirect(self):
        denied = self._guard(owner=True)
        if denied:
            return denied
        response = redirect('/settings/notifications', code=302)
        response.headers['Cache-Control'] = 'no-store'
        return response

    def save_email(self):
        denied = self._guard(owner=True, csrf=True)
        if denied:
            return denied
        try:
            if 'EMAIL_ENABLED' in os.environ:
                return self.render_page(error='Email notifications are managed by the environment.', status=400, expanded_provider='email')
            settings, actor = self._settings(), self.adapter.actor()
            self.adapter.connections.save({'EMAIL_ENABLED': 'true' if request.form.get('enabled') == '1' else 'false'},
                guard=lambda db: settings.validate_actor(actor, db, owner=True))
        except PermissionError:
            return self._response(ACCESS_ERROR, 403)
        except (sqlite3.Error, OSError, ValueError):
            return self._response('Keep could not save Email settings. Try again shortly.', 503)
        self.adapter.log_activity('notification-email-updated', 'Updated Email notifications')
        return self._redirect('Email settings saved.', provider='email')

    def save_installation(self):
        denied = self._guard(owner=True, csrf=True)
        if denied:
            return denied
        try:
            settings = self._settings(initialize=True)
            managed = settings.installation_view()['fields']['PUSHOVER_ENABLED']['managed']
            if managed and 'enabled' in request.form:
                return self.render_page(error='Pushover notifications are managed by the environment.', status=400, expanded_provider='pushover')
            settings.save_installation(self.adapter.actor(), enabled=None if managed else request.form.get('enabled') == '1',
                                       token_mode=request.form.get('token_mode', 'keep'), token=request.form.get('app_token', ''), now=self.now())
        except PermissionError:
            return self._response(ACCESS_ERROR, 403)
        except ValueError:
            return self.render_page(error='Check the Pushover settings and try again.', status=400, expanded_provider='pushover')
        except (sqlite3.Error, OSError):
            return self._response('Keep could not save Pushover settings. Try again shortly.', 503)
        self.adapter.log_activity('notification-pushover-updated', 'Updated Pushover notifications')
        return self._redirect('Pushover settings saved.', provider='pushover')

    def channel(self, provider):
        denied = self._guard(owner=True, csrf=True)
        if denied:
            return denied
        form = request.form
        channel_id = form.get('channel_id', '')
        action = form.get('action')
        if action not in ('save', 'remove') or (channel_id and not TEST_ID.fullmatch(channel_id)):
            return self._response('Invalid destination.', 400)
        draft = None
        label = 'Webhook' if provider == 'webhook' else CHANNELS[provider].TITLE + ' ' + CHANNELS[provider].UNIT
        try:
            settings, actor = self._settings(initialize=True), self.adapter.actor()
            if action == 'remove':
                if form.get('confirm_remove') != '1':
                    return self.render_page(error='Confirm removal first.', status=400, expanded_provider=provider)
                settings.remove_channel(actor, provider, channel_id, now=self.now())
                message = label + ' removed.'
            else:
                selected = form.getlist('collection_id')
                if any(not c.isdecimal() or len(c) > 9 for c in selected):
                    return self._response('Invalid collection.', 400)
                draft = dict(name=form.get('name', '').strip(), enabled=form.get('enabled') == '1',
                             events=set(form.getlist('event')), collections={int(c) for c in selected},
                             include_names=form.get('include_names') == '1')
                channel_id = settings.save_channel(actor, provider, channel_id=channel_id,
                    form=form, available_collections=self.adapter.collections(), now=self.now(), **draft)
                session['notification_open_channel'] = channel_id
                message = label + ' saved.'
        except PermissionError:
            return self._response(ACCESS_ERROR, 403)
        except ValueError as error:
            return self.render_page(error=str(error), status=400, expanded_provider=provider,
                                    channel_draft=dict(id=channel_id, **draft) if draft else None)
        except (sqlite3.Error, OSError):
            return self._response('Keep could not save the destination. Try again shortly.', 503)
        self.adapter.log_activity(f'notification-{provider}-updated', message)
        return self._redirect(message, provider=provider)

    def _run_test(self, provider, **scope):
        settings, actor = self._settings(initialize=True), self.adapter.actor()
        if provider == 'email':
            installation = self._email_installation(settings, actor)
            if not installation['enabled'] or not installation['configured']:
                return 'Enable and configure Email before testing.', False
        reservation = settings.reserve_test(actor, TEST_KINDS[provider], now=self.now(), **scope)
        if reservation.state != 'reserved':
            return {
                'unconfigured': 'Save the required notification settings first.',
                'review': 'A previous test delivery needs review.',
                'cooldown': 'Wait briefly before testing again.',
                'quota': 'Delivery is temporarily limited. Try again later.',
                'busy': 'A notification test is already running.',
            }.get(reservation.state, 'The test is unavailable. Try again later.'), False
        if not self.adapter.current_account_session():
            result = notifications.Outcome('cancelled', 'preferences_changed')
        else:
            try:
                actor = self.adapter.actor()
                if provider in CHANNELS:
                    module = CHANNELS[provider]
                    endpoint = settings.channel_test_endpoint(actor, provider, reservation.id)
                    result = (module.send(endpoint, module.notice(
                        'Keep test notification', f'Your {module.TITLE} notifications are working.'))
                        if endpoint is not None else notifications.Outcome('cancelled', 'preferences_changed'))
                elif provider == 'email':
                    address = settings.email_test_recipient(actor, reservation_id=reservation.id)
                    installation = self._email_installation(settings, actor)
                    result = (self.adapter.send_email_test(address) if address and installation['enabled'] and installation['configured']
                              else notifications.Outcome('cancelled', 'preferences_changed'))
                else:
                    credentials = settings.validation_credentials(actor, reservation_id=reservation.id)
                    result = (self.adapter.send_push_test(credentials) if credentials
                              else notifications.Outcome('cancelled', 'preferences_changed'))
            except PermissionError:
                result = notifications.Outcome('cancelled', 'preferences_changed')
            except Exception:
                # An exception after submission cannot prove the message was not accepted.
                result = notifications.Outcome('review', 'email_uncertain' if provider == 'email' else 'response_uncertain')
        if not settings.complete_test(reservation.id, result, now=self.now()):
            return 'Test delivery needs review.', False
        state = getattr(result, 'state', None)
        message = {'accepted': 'Test notification sent.', 'review': 'Test delivery needs review.',
                   'rejected': 'Test notification was rejected. Check the saved settings.',
                   'retry': 'The test could not be sent. Try again later.',
                   'cancelled': 'Settings changed before the test. Try again.'}.get(state, 'Test delivery needs review.')
        status = getattr(result, 'http_status', None)
        if provider == 'webhook' and type(status) is int and 100 <= status <= 599:
            message = f'HTTP {status} · {message}'
        return message, state == 'accepted'

    def test(self, provider):
        denied = self._guard(owner=True, csrf=True)
        if denied:
            return denied
        if provider not in notifications.PROVIDERS:
            return self._response('Unknown notification provider.', 404)
        try:
            scope = {}
            if provider in CHANNELS:
                channel_id = request.form.get('channel_id', '')
                if not TEST_ID.fullmatch(channel_id):
                    return self._response('Choose a saved destination.', 400)
                scope['channel_id'] = channel_id
                session['notification_open_channel'] = channel_id
            message, accepted = self._run_test(provider, **scope)
        except PermissionError:
            return self._response(ACCESS_ERROR, 403)
        except (sqlite3.Error, OSError, ValueError):
            return self._response('Keep could not record the test. Check recent deliveries before trying again.', 503)
        return self._redirect(message, provider=provider) if accepted else self.render_page(error=message, status=400, expanded_provider=provider)

    def handle_personal(self, action, form=None):
        """Root calls before its legacy Email/appearance branch.

        Returns handled/saved/error/test_feedback/response. Return response
        immediately when present; successful saves use the normal saved redirect.
        Test feedback renders Preferences with saved=False and no saved notice.
        """
        result = dict(handled=action in ('pushover', 'test-pushover', 'discard-pushover-test'),
                      saved=False, error=None, test_feedback=None, response=None)
        if not result['handled']:
            return result
        denied = self._guard(owner=True, csrf=True)
        if denied:
            result['response'] = denied
            return result
        form = request.form if form is None else form
        try:
            if action == 'pushover':
                settings, actor = self._settings(initialize=True), self.adapter.actor()
                enabled = form.get('receive_pushover') == '1'
                previous = settings.preferences_view(actor, available_collections=self.adapter.collections())
                collections = ({int(value) for value in form.getlist('pushover_collection_id')}
                               if enabled or 'pushover_collection_id' in form else previous['collections'])
                events = set(form.getlist('pushover_event')) if enabled or 'pushover_event' in form else previous['events']
                # Only redisplay non-secret fields. Never put submitted keys in HTML or session data.
                result['push_draft'] = dict(enabled=enabled, events=events, collections=collections,
                                            device=form.get('device', previous['device'])[:25])
                if enabled and not collections and events & notifications.COLLECTION_EVENTS:
                    group = 'keep' if events & notifications.KEEP_COLLECTION_EVENTS else 'media'
                    result['collection_error'] = result['error'] = COLLECTION_ERRORS[group]
                    return result
                settings.save_preferences(actor, enabled=enabled, collections=collections, events=events,
                    available_collections=self.adapter.collections(), key_mode=form.get('key_mode', 'keep'),
                    user_key=form.get('user_key', ''), device=form.get('device'), now=self.now())
                self.adapter.log_activity('personal-pushover-updated', 'Updated Pushover preferences')
                result['saved'] = True
            elif action == 'discard-pushover-test':
                test_id = form.get('test_id', '')
                if not TEST_ID.fullmatch(test_id) or not self._settings(initialize=True).discard_test(self.adapter.actor(), test_id, now=self.now()):
                    result['error'] = 'That test delivery is unavailable for review.'
                else:
                    result['test_feedback'] = 'Test delivery discarded.'
            else:
                result['test_feedback'], _ = self._run_test('pushover')
        except PermissionError:
            result['error'] = ACCESS_ERROR
        except ValueError:
            result['error'] = 'Check your Pushover key, events and collections, then try again.'
        except (sqlite3.Error, OSError):
            result['error'] = ('Keep could not record the test. Check its status before trying again.'
                               if action == 'test-pushover' else 'Keep could not save notification settings. Try again shortly.')
        return result

    def save_owner_preferences(self):
        result = self.handle_personal('pushover')
        if result['response'] is not None:
            return result['response']
        if result['saved']:
            return self._redirect('Pushover delivery settings saved.', provider='pushover')
        return self.render_page(error=result['error'], status=400, expanded_provider='pushover',
                                push_draft=result.get('push_draft'), collection_error=result.get('collection_error'))

    def review(self):
        denied = self._guard(owner=True, csrf=True)
        if denied:
            return denied
        batch = request.form.get('batch_id', '')
        provider = request.form.get('provider', '')
        destination = request.form.get('destination_id', '')
        action = request.form.get('action', '')
        if (provider not in notifications.PROVIDERS or action not in ('discard', 'retry')
                or not 1 <= len(batch) <= 128 or not 1 <= len(destination) <= 256
                or any(ord(char) < 32 or ord(char) == 127 for char in batch + destination)):
            return self.render_page(error='Choose a valid delivery review action.', status=400)
        if action == 'retry' and request.form.get('confirm_duplicate') != '1':
            return self.render_page(error='Confirm the possible duplicate before resending.', status=400)
        try:
            if batch.startswith('test:'):
                test_id, actor, settings = batch[5:], self.adapter.actor(), self._settings(initialize=True)
                view = next((row for row in settings.test_views(actor, test_id=test_id) if row['id'] == test_id), None)
                if (not TEST_ID.fullmatch(test_id) or destination != actor.user_id or not view or action != 'discard'
                        or view['kind'] != TEST_KINDS[provider]):
                    return self.render_page(error='That test delivery is unavailable for review.', status=404)
                changed = settings.discard_test(actor, test_id, now=self.now())
            else:
                core = self._core()
                view = next((row for row in core.snapshot(batch_id=batch, limit=500)
                             if row['provider'] == provider and row['destination_id'] == destination), None)
                if not view or view['state'] not in ('review', 'rejected') or action == 'retry' and destination == 'legacy-held':
                    return self.render_page(error='That delivery is unavailable for review.', status=404)
                settings, actor = self._settings(), self.adapter.actor()
                changed = self._core(read_only=False).resolve_review(batch, provider, destination, action=action, now=self.now(),
                    guard=lambda db: settings.validate_actor(actor, db, owner=True))
            if not changed:
                return self.render_page(error='That delivery changed. Refresh and try again.', status=409)
        except PermissionError:
            return self._response(ACCESS_ERROR, 403)
        except (sqlite3.Error, OSError, ValueError):
            return self._response('Keep could not save the review. Try again shortly.', 503)
        self.adapter.log_activity('notification-reviewed', 'Discarded notification delivery' if action == 'discard' else 'Queued notification resend')
        if request.form.get('return_activity') == '1':
            session['settings_notice'] = 'delivery-' + action
            if request.form.get('return_review') == '1':
                return redirect('/settings/activity?filter=review', code=303)
            return redirect('/settings/activity?filter=deliveries', code=303)
        return self._redirect('Delivery discarded.' if action == 'discard' else 'Delivery queued to resend.')


def register_routes(app, adapter):
    routes = Routes(app, adapter)
    app.add_url_rule('/settings/notifications', 'settings_notifications', routes.render_page, methods=['GET'])
    app.add_url_rule('/settings/notifications/email', 'save_notification_email', routes.save_email, methods=['POST'])
    for key in CHANNELS:
        app.add_url_rule('/settings/notifications/' + key, 'save_notification_' + key,
                         routes.channel, defaults={'provider': key}, methods=['POST'])
    app.add_url_rule('/settings/notifications/pushover', 'save_notification_pushover', routes.save_installation, methods=['POST'])
    app.add_url_rule('/settings/notifications/pushover/preferences', 'save_owner_pushover_preferences', routes.save_owner_preferences, methods=['POST'])
    app.add_url_rule('/settings/notifications/test/<provider>', 'test_notification_provider', routes.test, methods=['POST'])
    app.add_url_rule('/settings/notifications/review', 'review_notification_delivery', routes.review, methods=['POST'])
    if not any(rule.rule == '/settings/email' for rule in app.url_map.iter_rules()):
        app.add_url_rule('/settings/email', 'settings_email', routes.legacy_email_redirect, methods=['GET'])
    return routes
