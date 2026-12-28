"""Discord incoming webhooks. Only the transport sees the saved credential."""
import json
import math
import re
import time
from urllib.parse import urlsplit

import requests

from notifications import Outcome


WEBHOOK = re.compile(r'https://discord\.com/api/(?:v10/)?webhooks/([1-9][0-9]{15,19})/([A-Za-z0-9_-]{30,200})')
POSTER = re.compile(r'https://image\.tmdb\.org/t/p/(?:original|w[0-9]{2,4})/[A-Za-z0-9_-]{1,128}\.(?:jpg|png|webp)')


def webhook_id(url):
    match = WEBHOOK.fullmatch(url) if isinstance(url, str) else None
    if not match:
        raise ValueError('Enter the webhook URL copied from Discord.')
    return match[1]


def poster(value):
    # Never forward local artwork endpoints, signed URLs or Plex credentials.
    return value if isinstance(value, str) and POSTER.fullmatch(value) else ''


def _plain(value, limit):
    value = ' '.join(str(value).split())
    value = re.sub(r'([\\*_~|>\[\]#])', r'\\\1', value).replace('<', '‹').replace('@', '@\u200b')
    value = value.replace(chr(96), 'ʼ').replace('://', ':\u200b//')
    return value if len(value) <= limit else value[:limit - 1] + '…'


def _message(embeds, url):
    # Discord deduplicates embeds with identical links. Link only the first.
    if url and len(url) <= 2048:
        parsed = urlsplit(url)
        if (parsed.scheme in ('https', 'http') and parsed.hostname and parsed.username is None
                and not parsed.query and not parsed.fragment and not re.search(r'[\s\\]', url)):
            embeds[0]['url'] = url
    return {'allowed_mentions': {'parse': []}, 'embeds': embeds}


def _embed(title, description, image='', *, limit=150):
    result = {'color': 0xF5A623, 'title': _plain(title, 125), 'description': _plain(description, limit)}
    if poster(image):
        result['thumbnail'] = {'url': image}
    return result


def notice(subject, text, url='', image=''):
    return _message([_embed(subject, text, image, limit=900)], url)


def digest(items, url, *, artwork=lambda item: item.get('poster_url')):
    # One confirmed request per dispatch, within Discord's combined embed limit.
    embeds = []
    for item in items[:10]:
        year = f" ({item['year']})" if item.get('year') else ''
        days = item.get('days')
        remaining = ('Leaving soon' if days is None else 'Leaving today' if days <= 0
                     else f"Leaving in {days} {'day' if days == 1 else 'days'}")
        embeds.append(_embed(item['title'] + year, f"{item['collection']} · {remaining}",
                             artwork(item)))
    embeds[0]['author'] = {'name': 'Keep · Leaving'}
    if len(items) > 10:
        embeds[-1]['footer'] = {'text': f'And {len(items) - 10} more in Keep'}
    return _message(embeds, url)


def _body(response, deadline):
    if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
        return {}
    data = bytearray()
    try:
        for chunk in response.iter_content(1):
            if len(data) + len(chunk) > 65536 or time.monotonic() > deadline:
                return {}
            data.extend(chunk)
        result = json.loads(data)
        return result if isinstance(result, dict) else {}
    except (ValueError, RecursionError, requests.RequestException):
        return {}


def send(url, message):
    """Never follow redirects, replay a POST, or return raw provider errors."""
    try:
        expected = webhook_id(url)
    except ValueError:
        return Outcome('rejected', 'configuration')
    deadline = time.monotonic() + 15
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.post(url, params={'wait': 'true'}, json=message, timeout=(3, 5),
                              headers={'Accept-Encoding': 'identity'}, stream=True,
                              allow_redirects=False) as response:
                status = response.status_code
                if status == 429:
                    delay = _body(response, deadline).get('retry_after')
                    header = response.headers.get('Retry-After', '')
                    seconds = [60]
                    if type(delay) in (float, int) and 0 < delay <= 32 * 86400:
                        seconds.append(math.ceil(delay))
                    if re.fullmatch(r'[0-9]{1,8}', header):
                        seconds.append(int(header))
                    return Outcome('retry', 'quota', retry_at=time.time() + max(seconds))
                if 400 <= status < 500:
                    return Outcome('rejected', 'rejected')
                if status == 200:
                    body = _body(response, deadline)
                    if body.get('webhook_id') == expected and re.fullmatch(r'[0-9]{16,20}', str(body.get('id'))):
                        return Outcome('accepted')
    except requests.ConnectTimeout:
        return Outcome('retry', 'connect_failed')
    except requests.RequestException:
        pass
    return Outcome('review', 'response_uncertain')
