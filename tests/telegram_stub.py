"""A minimal python-telegram-bot stand-in, so handler wiring is testable.

bot.py is pure glue, but glue is exactly where a UX regression hides: which
handler consumes a plain message, which keyboard a screen gets, who is paged when
payment proof arrives. This stub is installed into sys.modules BEFORE
app.telegram.bot is imported, so the wiring can be driven without a network, a
token or the real library. It implements only what bot.py touches.
"""
from __future__ import annotations

import sys
import types


class InlineKeyboardButton:
    def __init__(self, text, callback_data=None, url=None):
        self.text, self.callback_data, self.url = text, callback_data, url


class InlineKeyboardMarkup:
    def __init__(self, keyboard):
        self.inline_keyboard = keyboard

    def flat(self):
        return [(b.text, b.callback_data, b.url) for row in self.inline_keyboard for b in row]


class Update:
    pass


class _ParseMode:
    HTML = 'HTML'


class _Bot:
    def __init__(self):
        self.messages = []
        self.photos = []
        self.stickers = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append({'chat_id': chat_id, 'text': text,
                              'reply_markup': kwargs.get('reply_markup')})
        return True

    async def send_photo(self, chat_id, photo, caption='', **kwargs):
        self.photos.append({'chat_id': chat_id, 'photo': photo, 'caption': caption})
        return True

    async def send_sticker(self, chat_id, sticker, **kwargs):
        self.stickers.append({'chat_id': chat_id, 'sticker': sticker})
        return True


class _Application:
    def __init__(self):
        self.bot = _Bot()
        self.handlers = []

    class _Builder:
        def token(self, _token):
            return self

        def build(self):
            return _Application()

    @classmethod
    def builder(cls):
        return cls._Builder()

    def add_handler(self, handler):
        self.handlers.append(handler)

    def command(self, name):
        for handler in self.handlers:
            if getattr(handler, 'command', None) == name:
                return handler.callback
        raise KeyError(name)

    def message_handler(self, kind):
        for handler in self.handlers:
            if getattr(handler, 'kind', None) == kind:
                return handler.callback
        raise KeyError(kind)

    def callback_handler(self):
        return self.message_handler('callback')


class CommandHandler:
    def __init__(self, command, callback):
        self.command, self.callback = command, callback


class CallbackQueryHandler:
    def __init__(self, callback):
        self.callback, self.kind = callback, 'callback'


class MessageHandler:
    def __init__(self, filter_spec, callback):
        self.callback, self.kind = callback, str(filter_spec)


class _Filter:
    """Just enough of the filter algebra for `filters.TEXT & ~filters.COMMAND`."""

    def __init__(self, name):
        self.name = name

    def __and__(self, other):
        return _Filter(self.name)

    def __invert__(self):
        return _Filter('not_'+self.name)

    def __str__(self):
        return self.name


class _Filters:
    TEXT = _Filter('text')
    PHOTO = _Filter('photo')
    COMMAND = _Filter('command')

    class Document:
        ALL = _Filter('document')


def install():
    """Register the stub modules. Idempotent."""
    telegram = types.ModuleType('telegram')
    telegram.InlineKeyboardButton = InlineKeyboardButton
    telegram.InlineKeyboardMarkup = InlineKeyboardMarkup
    telegram.Update = Update

    constants = types.ModuleType('telegram.constants')
    constants.ParseMode = _ParseMode

    error = types.ModuleType('telegram.error')

    class TelegramError(Exception):
        pass

    class BadRequest(TelegramError):
        pass

    class Forbidden(TelegramError):
        pass

    error.TelegramError, error.BadRequest, error.Forbidden = TelegramError, BadRequest, Forbidden

    ext = types.ModuleType('telegram.ext')
    ext.Application = _Application
    ext.CommandHandler = CommandHandler
    ext.CallbackQueryHandler = CallbackQueryHandler
    ext.MessageHandler = MessageHandler
    ext.filters = _Filters
    ext.ContextTypes = types.SimpleNamespace(DEFAULT_TYPE=object)

    telegram.constants, telegram.error, telegram.ext = constants, error, ext
    sys.modules.update({'telegram': telegram, 'telegram.constants': constants,
                        'telegram.error': error, 'telegram.ext': ext})
    return telegram


# ------------------------------------------------------------------- updates
class _Query:
    def __init__(self, message, data):
        self.message, self.data = message, data
        self.answers = []
        self.edits = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append({'text': text, 'alert': show_alert})

    async def edit_message_text(self, text, **kwargs):
        self.edits.append({'text': text, 'reply_markup': kwargs.get('reply_markup')})
        self.message.replies.append(self.edits[-1])


class Message:
    def __init__(self, text='', caption='', photo=None, document=None):
        self.text, self.caption = text, caption
        self.photo = photo or None
        self.document = document
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append({'text': text, 'reply_markup': kwargs.get('reply_markup')})
        return True


class User:
    def __init__(self, user_id, username='tester', first_name='Test'):
        self.id, self.username, self.first_name = user_id, username, first_name
        self.language_code = 'en'
        self.is_bot = False


class Chat:
    def __init__(self, chat_id):
        self.id = chat_id


class FakeUpdate:
    def __init__(self, user_id, text='', caption='', photo=None, document=None, callback=None):
        self.effective_user = User(user_id)
        self.effective_chat = Chat(user_id)
        self.effective_message = Message(text=text, caption=caption, photo=photo,
                                         document=document)
        self.callback_query = _Query(self.effective_message, callback) if callback else None

    @property
    def replies(self):
        return self.effective_message.replies

    def last_text(self):
        return self.replies[-1]['text'] if self.replies else ''

    def last_buttons(self):
        markup = self.replies[-1]['reply_markup'] if self.replies else None
        return markup.flat() if markup else []


class Context:
    def __init__(self, args=None):
        self.args = list(args or [])


class Photo:
    def __init__(self, file_id):
        self.file_id = file_id


class Document:
    def __init__(self, file_id):
        self.file_id = file_id
