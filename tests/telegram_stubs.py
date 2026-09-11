"""Minimal python-telegram-bot stand-ins so the handler wiring can be unit tested.

If the real library is installed it is used as-is; these stubs only fill in for a
missing dependency (CI images without python-telegram-bot). Either way the
Application itself is replaced by a mock in the tests, so no token or network is
involved.
"""
from __future__ import annotations

import sys
import types


def ensure_telegram_module():
    try:
        import telegram                                   # noqa: F401
        import telegram.constants                         # noqa: F401
        import telegram.ext                               # noqa: F401
        return False
    except ImportError:
        pass

    telegram = types.ModuleType('telegram')

    class InlineKeyboardButton:
        def __init__(self, text, callback_data=None, url=None):
            self.text, self.callback_data, self.url = text, callback_data, url

    class InlineKeyboardMarkup:
        def __init__(self, keyboard):
            self.inline_keyboard = keyboard

    telegram.InlineKeyboardButton = InlineKeyboardButton
    telegram.InlineKeyboardMarkup = InlineKeyboardMarkup

    constants = types.ModuleType('telegram.constants')

    class ParseMode:
        HTML = 'HTML'

    constants.ParseMode = ParseMode

    ext = types.ModuleType('telegram.ext')

    class _Filter:
        def __and__(self, other):
            return self

        def __invert__(self):
            return self

    class _Filters:
        TEXT = _Filter()
        COMMAND = _Filter()
        PHOTO = _Filter()

    class Handler:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs

    class _Builder:
        def token(self, _token):
            return self

        def build(self):
            raise RuntimeError('the tests patch Application, never build it')

    class Application:
        @staticmethod
        def builder():
            return _Builder()

    ext.Application = Application
    ext.CommandHandler = Handler
    ext.CallbackQueryHandler = Handler
    ext.MessageHandler = Handler
    ext.filters = _Filters()

    telegram.constants = constants
    telegram.ext = ext
    sys.modules['telegram'] = telegram
    sys.modules['telegram.constants'] = constants
    sys.modules['telegram.ext'] = ext
    return True


class FakeMessage:
    def __init__(self, text='', photo=None):
        self.text = text
        self.photo = photo or []
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append({'text': text, 'kwargs': kwargs})
        return self


class FakePhoto:
    def __init__(self, file_id):
        self.file_id = file_id


class FakeUser:
    def __init__(self, user_id, username='tester', first_name='Test'):
        self.id = user_id
        self.username = username
        self.first_name = first_name
        self.language_code = 'en'


class FakeChat:
    def __init__(self, chat_id):
        self.id = chat_id


class FakeCallbackQuery:
    def __init__(self, data, message):
        self.data = data
        self.message = message
        self.answers = []
        self.edits = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append(text)

    async def edit_message_text(self, text, **kwargs):
        self.edits.append({'text': text, 'kwargs': kwargs})


class FakeUpdate:
    def __init__(self, user_id, text='', photo=None, callback_data=None):
        self.effective_user = FakeUser(user_id)
        self.effective_chat = FakeChat(user_id)
        self.effective_message = FakeMessage(text=text, photo=photo)
        self.callback_query = (FakeCallbackQuery(callback_data, self.effective_message)
                              if callback_data else None)

    @property
    def sent(self):
        texts = [r['text'] for r in self.effective_message.replies]
        if self.callback_query:
            texts = [e['text'] for e in self.callback_query.edits]+texts
        return texts

    @property
    def last(self):
        return self.sent[-1] if self.sent else ''


class FakeContext:
    def __init__(self, args=None):
        self.args = list(args or [])
