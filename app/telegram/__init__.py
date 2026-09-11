"""NeuroPulse Telegram subsystem.

Lazy exports so importing a pure helper (formatters, callbacks, subscription)
never requires python-telegram-bot or SQLAlchemy to be installed.
"""
__all__ = ['TelegramBot', 'BotConfig']


def __getattr__(name):
    if name == 'TelegramBot':
        from .bot import TelegramBot
        return TelegramBot
    if name == 'BotConfig':
        from .config import BotConfig
        return BotConfig
    raise AttributeError(name)
