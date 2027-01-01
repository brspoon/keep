"""Telegram Bot API delivery for private chats, groups and channels."""
from dataclasses import dataclass
from html import escape
import re

import discord_webhook
from notifications import Outcome, post_json, safe_link
import pushover


TITLE = 'Telegram'
UNIT = 'chat'
DESCRIPTION = 'Bot messages for chats, groups and channels.'
ARTWORK = True
PUBLIC_COLUMNS = ''
TOKEN = re.compile(r'([1-9][0-9]{4,19}):[A-Za-z0-9_-]{30,128}')
CHAT = re.compile(r'-?[1-9][0-9]{0,18}|@[A-Za-z][A-Za-z0-9_]{3,31}')


@dataclass(frozen=True, repr=False)
class Endpoint:
    token: str
    chat_id: str


def configure(form, previous):
    token = form.get('token', '').strip() or (previous['token'] if previous else '')
    chat = form.get('chat_id', '').strip() or (previous['chat_id'] if previous else '')
    match = TOKEN.fullmatch(token)
    if not match:
        raise ValueError('Enter the bot token from BotFather.')
    if not CHAT.fullmatch(chat):
        raise ValueError('Enter a numeric chat ID or a public channel username starting with @.')
    return dict(token=token, bot_id=match[1], chat_id=chat.lower()), ('token', 'chat_id')


def endpoint(row):
    return Endpoint(row['token'], row['chat_id'])


def digest(items, url, *, artwork):
    return notice('Keep · Leaving', pushover.digest_message(items), url, artwork(items[0]))


def notice(title, text, url='', image='', *, kind='test'):
    # Limit the rendered caption in UTF-16 units before escaping markup.
    photo = discord_webhook.poster(image)
    limit = 1024 if photo else 4096
    remaining = 2 * limit - len((title + '\n').encode('utf-16-le'))
    if len(text.encode('utf-16-le')) > remaining:
        text = text.encode('utf-16-le')[:remaining - 2].decode('utf-16-le', errors='ignore') + '…'
    formatted = f'<b>{escape(title)}</b>\n{escape(text)}'
    payload = {'parse_mode': 'HTML'}
    if photo:
        payload.update(photo=photo, caption=formatted)
    else:
        payload.update(text=formatted, link_preview_options={'is_disabled': True})
    link = safe_link(url)
    if link:
        payload['reply_markup'] = {'inline_keyboard': [[{'text': 'Open in Keep', 'url': link}]]}
    return payload


def _delay(body):
    parameters = body.get('parameters')
    return parameters.get('retry_after') if isinstance(parameters, dict) else None


def private_chat(endpoint):
    """Check the saved recipient before sending any recovery information."""
    if not TOKEN.fullmatch(endpoint.token) or not CHAT.fullmatch(endpoint.chat_id) or not endpoint.chat_id.isdigit():
        return False

    def accepted(body):
        chat = body.get('result')
        return (body.get('ok') is True and isinstance(chat, dict) and chat.get('type') == 'private'
                and str(chat.get('id')) == endpoint.chat_id)

    return post_json(f'https://api.telegram.org/bot{endpoint.token}/getChat',
                     {'chat_id': endpoint.chat_id}, accepted).state == 'accepted'


def send(endpoint, message):
    if not TOKEN.fullmatch(endpoint.token) or not CHAT.fullmatch(endpoint.chat_id):
        return Outcome('rejected', 'configuration')
    method = 'sendPhoto' if 'photo' in message else 'sendMessage'
    url = f'https://api.telegram.org/bot{endpoint.token}/{method}'

    def accepted(body):
        result = body.get('result')
        return (body.get('ok') is True and isinstance(result, dict)
                and type(result.get('message_id')) is int)

    return post_json(url, dict(message, chat_id=endpoint.chat_id), accepted, quota_delay=_delay)
