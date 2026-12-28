"""Post notifications to an owner's Gotify applications."""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit

from notifications import Outcome, post_json, safe_link, server_origin
import pushover


TITLE = 'Gotify'
UNIT = 'application'
DESCRIPTION = 'Push alerts through your Gotify server.'
ARTWORK = False
PUBLIC_COLUMNS = ',server,priority,failure_priority'
TOKEN = re.compile(r'[a-zA-Z0-9._~-]{1,512}')


@dataclass(frozen=True, repr=False)
class Endpoint:
    server: str
    token: str
    priority: int
    failure_priority: int


def server_url(value):
    try:
        parsed = urlsplit(value)
        origin = server_origin(f'{parsed.scheme}://{parsed.netloc}')
    except ValueError:
        raise ValueError('Enter the Gotify server URL without credentials.') from None
    if (len(value) > 300 or re.search(r'[\s?#\\]', value)
            or not re.fullmatch(r'(?:/[A-Za-z0-9_-]+)*/?', parsed.path)):
        raise ValueError('Check the Gotify server URL and optional path.')
    return origin + parsed.path.rstrip('/')


def configure(form, previous):
    server = server_url(form.get('server', '').strip())
    token = form.get('token', '').strip()
    if not token and previous and server == previous['server']:
        token = previous['token']
    if not TOKEN.fullmatch(token):
        raise ValueError('Enter the application token for this Gotify server.')
    priority = form.get('priority', '5')
    failure = form.get('failure_priority', '8')
    if not all(re.fullmatch(r'[0-9]|10', p) for p in (priority, failure)):
        raise ValueError('Choose priorities from 0 to 10.')
    return dict(server=server, token=token, priority=int(priority),
                failure_priority=int(failure)), ('server', 'token')


def endpoint(row):
    return Endpoint(row['server'], row['token'], row['priority'], row['failure_priority'])


def digest(items, url, *, artwork=None):
    return notice('Keep · Leaving', pushover.digest_message(items), url)


def notice(title, text, url='', image='', *, kind='test'):
    payload = dict(title=title, message=text)
    if link := safe_link(url):
        payload['extras'] = {'client::notification': {'click': {'url': link}}}
    return payload, kind in ('CONNECTION_FAILED', 'JOB_FAILED')


def send(endpoint, message):
    try:
        if server_url(endpoint.server) != endpoint.server or not TOKEN.fullmatch(endpoint.token):
            return Outcome('rejected', 'configuration')
    except ValueError:
        return Outcome('rejected', 'configuration')
    payload, failed = message
    priority = endpoint.failure_priority if failed else endpoint.priority
    return post_json(endpoint.server + '/message', dict(payload, priority=priority),
                     lambda receipt: type(receipt.get('id')) is int and receipt['id'] > 0,
                     headers={'X-Gotify-Key': endpoint.token})
