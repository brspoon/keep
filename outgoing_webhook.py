"""Outbound JSON notifications. Keep never evaluates templates or follows redirects."""
from dataclasses import dataclass
import json
import re
from urllib.parse import urlsplit

from notifications import Outcome, post_json, safe_link, server_origin
import pushover


TITLE = 'Webhooks'
UNIT = 'webhook'
DESCRIPTION = 'Send events to your apps as JSON.'
ARTWORK = False
PUBLIC_COLUMNS = ",body_template,headers_json != '{}' AS has_headers"
VARIABLE = re.compile(r'\{(event|title|message|url)\}')
BLOCKED = {'host', 'connection', 'expect', 'upgrade', 'cookie', 'set-cookie', 'forwarded',
           'transfer-encoding', 'te', 'trailer', 'via', 'origin', 'referer', 'user-agent',
           'x-real-ip', 'x-http-method-override', 'x-original-url', 'x-rewrite-url'}


@dataclass(frozen=True, repr=False)
class Endpoint:
    url: str
    headers: dict
    body_template: str


def _validate(url, headers):
    try:
        parsed = urlsplit(url)
        server_origin(f'{parsed.scheme}://{parsed.netloc}')
    except ValueError:
        raise ValueError('Enter a webhook URL without embedded credentials.') from None
    if len(url) > 2048 or re.search(r'[\s\\#\x00-\x1f\x7f]', url):
        raise ValueError('Check the webhook URL.')
    if parsed.scheme != 'https' and (headers or parsed.query):
        raise ValueError('Use HTTPS for authentication headers and query strings.')
    seen = set()
    for key, value in headers.items():
        name = key.lower()
        if (not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,63}', key) or name in seen or name in BLOCKED
                or name.startswith(('proxy-', 'content-', 'accept', 'x-forwarded-', 'sec-'))
                or not re.fullmatch(r'[!-~][ -~]{0,1023}', value)):
            raise ValueError('Use a different authentication header name and a single-line value.')
        seen.add(name)


def _custom_body(template, message):
    # Substitute in string values after parsing so media text cannot inject JSON keys.
    substitutions = 0

    def replace(match):
        nonlocal substitutions
        substitutions += 1
        if substitutions > 24:
            raise ValueError
        return message[match[1]]

    def expand(value, depth=0):
        if depth > 10:
            raise ValueError
        if isinstance(value, dict):
            return {k: expand(v, depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v, depth + 1) for v in value]
        if isinstance(value, str):
            return VARIABLE.sub(replace, value)
        return value

    try:
        if len(template) > 4096:
            raise ValueError
        data = json.loads(template)
        if not isinstance(data, dict) or not data:
            raise ValueError
        json.dumps(data, allow_nan=False)
        return expand(data)
    except (ValueError, RecursionError):
        raise ValueError('Enter a JSON object up to 4,096 characters with at most 24 substitutions.') from None


def configure(form, previous):
    url = form.get('url', '').strip() or (previous['url'] if previous else '')
    headers = {}
    for suffix in ('', '_2'):
        name = form.get('header_name' + suffix, '').strip()
        value = form.get('header_value' + suffix, '')
        if name or value:
            if name in headers:
                raise ValueError('Use distinct authentication header names.')
            headers[name] = value
    clear = form.get('clear_headers') == '1'
    if clear and headers:
        raise ValueError('Choose whether to replace or remove saved headers.')
    if previous and not headers and not clear:
        headers = json.loads(previous['headers_json'])
        if headers and previous['url'] != url:
            raise ValueError('Replace or remove the saved headers when changing webhook URLs.')
    _validate(url, headers)
    body = form.get('body_template', '').strip()
    if body:
        _custom_body(body, notice('Keep', 'Test'))
    return dict(url=url, headers_json=json.dumps(headers, sort_keys=True), body_template=body), ('url', 'headers_json')


def endpoint(row):
    return Endpoint(row['url'], json.loads(row['headers_json']), row['body_template'])


def notice(title, text, url='', image='', *, kind='test'):
    return dict(event=kind, title=title, message=text, url=safe_link(url))


def digest(items, url, *, artwork=None):
    result = notice('Keep · Leaving', pushover.digest_message(items), url, kind='LEAVING_SUMMARY')
    result['items'] = [dict(title=item['title'], year=item.get('year'), collection=item['collection'],
                            days=item.get('days'), reminder=bool(item.get('urgent'))) for item in items]
    return result


def send(endpoint, message):
    try:
        _validate(endpoint.url, endpoint.headers)
        payload = _custom_body(endpoint.body_template, message) if endpoint.body_template else message
    except ValueError:
        return Outcome('rejected', 'configuration')
    return post_json(endpoint.url, payload, None, headers=endpoint.headers)
