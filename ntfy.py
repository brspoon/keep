"""Publish one notification to one saved ntfy topic."""
from dataclasses import dataclass
import re
import time
from urllib.parse import urlsplit

import requests

import pushover

from notifications import Outcome, provider_json


DEFAULT_SERVER = 'https://ntfy.sh'
RESERVED = {'docs', 'static', 'file', 'app', 'metrics', 'account', 'settings', 'signup', 'login', 'v1'}


TITLE = 'ntfy'
UNIT = 'topic'
DESCRIPTION = 'Push alerts for ntfy.sh or your own server.'
ARTWORK = False
PUBLIC_COLUMNS = ",server,priority,token != '' AS has_token"


def configure(form, previous):
    server = server_url(form.get('server', '').strip())
    topic = form.get('topic', '').strip()
    token = form.get('token', '').strip()
    clear = form.get('clear_token') == '1'
    if clear and token:
        raise ValueError('Choose whether to replace or remove the token.')
    if previous:
        if server != previous['server'] and (not topic or (previous['token'] and not token and not clear)):
            raise ValueError('For a new server, enter the topic again and replace or remove any saved token.')
        topic = topic or previous['topic']
        if not token and not clear:
            token = previous['token']
    priority = form.get('priority', '3')
    if priority not in ('1', '2', '3', '4', '5'):
        raise ValueError('Choose a priority for this topic.')
    fields = dict(server=server, topic=topic, token=token, priority=int(priority))
    Endpoint(**fields).validate()
    return fields, ('server', 'topic', 'token')


def endpoint(row):
    return Endpoint(row['server'], row['topic'], row['token'], row['priority'])


def server_url(value):
    """Only a server origin. Topics and credentials travel separately."""
    error = 'Enter the ntfy server URL without a topic, credentials or query string.'
    if (not isinstance(value, str) or len(value) > 300 or
            not re.fullmatch(r'https?://(?:[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*|\[[a-fA-F0-9:.]+\])(?::[0-9]{1,5})?/?', value)):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if port == 0:
        raise ValueError(error)
    host = parsed.hostname
    if host == 'ntfy.sh' and parsed.scheme != 'https':
        raise ValueError('Use HTTPS for ntfy.sh.')
    if ':' in host:
        host = f'[{host}]'
    if port and port != (443 if parsed.scheme == 'https' else 80):
        host += f':{port}'
    return f'{parsed.scheme}://{host}'


@dataclass(frozen=True, repr=False)
class Endpoint:
    server: str
    topic: str
    token: str
    priority: int

    def validate(self):
        if server_url(self.server) != self.server:
            raise ValueError('Check the ntfy server URL.')
        if self.topic in RESERVED or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', self.topic):
            raise ValueError('Choose a non-reserved topic with up to 64 letters, numbers, dashes or underscores.')
        if self.token and not self.server.startswith('https://'):
            raise ValueError('Use HTTPS to send an access token.')
        if self.token and (len(self.token) > 512 or not re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', self.token)):
            raise ValueError('Check the ntfy access token.')
        if type(self.priority) is not int or not 1 <= self.priority <= 5:
            raise ValueError('Choose a priority for this topic.')


def digest(items, url, *, artwork=None):
    return notice('Keep · Leaving', pushover.digest_message(items), url)


def notice(title, text, url='', image='', *, kind='test'):
    # ntfy limits message bytes, not characters. Keep one receipt per dispatch.
    if len(text.encode()) > 4096:
        text = text.encode()[:4093].decode('utf-8', errors='ignore') + '…'
    result = {'title': title, 'message': text}
    if url and len(url) <= 2048 and not re.search(r'[\s\\?#]', url):
        try:
            parsed = urlsplit(url)
            if parsed.scheme in ('http', 'https') and parsed.hostname and parsed.username is None:
                result['click'] = url
        except ValueError:
            pass
    return result


def send(endpoint, message):
    """Only a matching publish receipt confirms acceptance. Never replay uncertain sends."""
    try:
        endpoint.validate()
    except ValueError:
        return Outcome('rejected', 'configuration')
    headers = {'Accept-Encoding': 'identity'}
    if endpoint.token:
        headers['Authorization'] = 'Bearer ' + endpoint.token
    payload = dict(message, topic=endpoint.topic, priority=endpoint.priority)
    deadline = time.monotonic() + 15
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.post(endpoint.server + '/', json=payload, headers=headers, timeout=(3, 5),
                              stream=True, allow_redirects=False) as response:
                status = response.status_code
                if status == 429:
                    delay = response.headers.get('Retry-After', '')
                    seconds = int(delay) if re.fullmatch(r'[0-9]{1,8}', delay) else 60
                    return Outcome('retry', 'quota', retry_at=time.time() + max(60, seconds))
                if 400 <= status < 500:
                    return Outcome('rejected', 'rejected')
                if status == 200:
                    receipt = provider_json(response, deadline)
                    if (receipt.get('event') == 'message' and receipt.get('topic') == endpoint.topic
                            and isinstance(receipt.get('id'), str) and receipt['id']):
                        return Outcome('accepted')
    except requests.ConnectTimeout:
        return Outcome('retry', 'connect_failed')
    except requests.RequestException:
        pass
    return Outcome('review', 'response_uncertain')
