"""Handler registration and the single callback dispatcher.

One CallbackQueryHandler routes every button through:
    parse -> identity -> rate limit -> account state -> namespace authorization
    -> route table
so authorization can never be forgotten inside a screen, and malformed or stale
callback data is rejected in one place.
"""
import logging

from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler, filters

from .. import auth, formatters as fmt
from ..callbacks import Callback
from . import admin as admin_handlers, user as user_handlers
from .base import Ctx, answer, open_context, pop_await, read_callback, safe_reply

log = logging.getLogger(__name__)

ROUTES = {}
ROUTES.update(user_handlers.ROUTES)
ROUTES.update(admin_handlers.ROUTES)

LEGACY_COMMANDS = ('status', 'stats', 'performance', 'last', 'keys')


def _synthetic(ns, action, *args):
    return Callback(ns, action, tuple(str(a) for a in args))


async def _entry(bot, update, tg_context, ns, action, *args):
    ctx = await open_context(bot, update, tg_context, cb=_synthetic(ns, action, *args))
    if ctx is None:
        return
    handler = ROUTES.get((ns, action))
    if handler is None:
        return await safe_reply(ctx, fmt.ERROR_TEXT)
    await handler(ctx)


def register(app, bot):
    """Attach every handler to the application."""

    async def cmd_start(update, tg_context):
        ctx = await open_context(bot, update, tg_context, cb=_synthetic('dashboard', 'home'))
        if ctx is None:
            return
        if ctx.user.get('created'):
            bot.log_event('INFO', f'New bot user {ctx.user.get("telegram_user_id")}')
            await safe_reply(ctx, f'👋 Welcome to <b>{fmt.BRAND}</b> — crypto event intelligence '
                                  'inside Telegram.')
        await user_handlers.home(ctx)

    async def cmd_dashboard(update, tg_context):
        await _entry(bot, update, tg_context, 'dashboard', 'home')

    async def cmd_alerts(update, tg_context):
        await _entry(bot, update, tg_context, 'alerts', 'latest', '1')

    async def cmd_critical(update, tg_context):
        await _entry(bot, update, tg_context, 'alerts', 'critical', '1')

    async def cmd_watchlist(update, tg_context):
        await _entry(bot, update, tg_context, 'watch', 'open')

    async def cmd_settings(update, tg_context):
        await _entry(bot, update, tg_context, 'settings', 'open')

    async def cmd_subscription(update, tg_context):
        await _entry(bot, update, tg_context, 'subscription', 'view')

    async def cmd_help(update, tg_context):
        await _entry(bot, update, tg_context, 'help', 'open')

    async def cmd_search(update, tg_context):
        ctx = await open_context(bot, update, tg_context, cb=_synthetic('search', 'open'))
        if ctx is None:
            return
        term = ' '.join(tg_context.args or []) if getattr(tg_context, 'args', None) else ''
        if term:
            await user_handlers.run_search(ctx, term)
        else:
            await user_handlers.search_open(ctx)

    async def cmd_myid(update, tg_context):
        ctx = await open_context(bot, update, tg_context)
        if ctx is None:
            return
        chat = update.effective_chat
        await safe_reply(ctx, f'🆔 Your Telegram user id: <code>{ctx.user["telegram_user_id"]}</code>\n'
                              f'💬 This chat id: <code>{getattr(chat, "id", "?")}</code>\n'
                              f'🛡️ Admin: <b>{"yes" if ctx.admin else "no"}</b>')

    async def cmd_admin(update, tg_context):
        ctx = await open_context(bot, update, tg_context, cb=_synthetic('admin', 'home'))
        if ctx is None:
            return
        if not ctx.admin:
            log.warning('Unauthorized /admin attempt by %s', ctx.user.get('telegram_user_id'))
            return await safe_reply(ctx, fmt.DENIED_TEXT)
        await admin_handlers.home(ctx)

    async def on_callback(update, tg_context):
        cb = read_callback(update)
        if cb is None:
            ctx = Ctx(bot, update, tg_context)
            await answer(ctx, fmt.STALE_TEXT, alert=True)
            return
        ctx = await open_context(bot, update, tg_context, cb=cb)
        if ctx is None:
            return
        access = auth.authorize_callback(cb, admin=ctx.admin)
        if not access:
            if access.reason == 'admin_only':
                log.warning('Blocked admin callback from user %s',
                            ctx.user.get('telegram_user_id'))
                await answer(ctx, fmt.DENIED_TEXT, alert=True)
            else:
                await answer(ctx, fmt.STALE_TEXT, alert=True)
            return
        handler = ROUTES.get(cb.key)
        if handler is None:
            await answer(ctx, fmt.STALE_TEXT, alert=True)
            return
        await handler(ctx)

    async def on_text(update, tg_context):
        pending = pop_await(tg_context)
        if not pending:
            return await _entry(bot, update, tg_context, 'dashboard', 'home')
        ctx = await open_context(bot, update, tg_context)
        if ctx is None:
            return
        kind = pending.get('kind')
        text = (update.effective_message.text or '').strip()
        if kind == 'search':
            await user_handlers.run_search(ctx, text)
        elif kind == 'watch_add':
            await user_handlers.add_watch_value(ctx, text)
        elif kind == 'admin_user_search':
            if not ctx.admin:
                return await safe_reply(ctx, fmt.DENIED_TEXT)
            await admin_handlers.run_user_search(ctx, text)
        else:
            await user_handlers.home(ctx)

    def legacy(name):
        async def handler(update, tg_context):
            chat = update.effective_chat
            tg_user = update.effective_user
            allowed = auth.is_admin(getattr(tg_user, 'id', 0), bot.config)
            configured = str(bot.config.alert_chat_id or '')
            if not allowed and configured and str(getattr(chat, 'id', '')) == configured:
                allowed = True                       # legacy behaviour preserved
            if not allowed:
                return await update.effective_message.reply_text(
                    'This command is restricted to administrators.')
            await getattr(bot, 'cmd_' + name)(update, tg_context)
        return handler

    async def on_error(update, tg_context):
        """No exception may kill the bot; users get a short, safe message."""
        error = getattr(tg_context, 'error', None)
        log.warning('Handler error: %s', type(error).__name__ if error else 'unknown')
        bot.log_event('ERROR', f'Handler error: {type(error).__name__ if error else "unknown"}')
        try:
            query = getattr(update, 'callback_query', None)
            if query is not None:
                await query.answer(text=fmt.ERROR_TEXT, show_alert=False)
                return
            message = getattr(update, 'effective_message', None)
            if message is not None:
                await message.reply_text(fmt.ERROR_TEXT)
        except Exception:
            return

    app.add_handler(CommandHandler('start', cmd_start))
    app.add_handler(CommandHandler('dashboard', cmd_dashboard))
    app.add_handler(CommandHandler('alerts', cmd_alerts))
    app.add_handler(CommandHandler('critical', cmd_critical))
    app.add_handler(CommandHandler('search', cmd_search))
    app.add_handler(CommandHandler('watchlist', cmd_watchlist))
    app.add_handler(CommandHandler('settings', cmd_settings))
    app.add_handler(CommandHandler('subscription', cmd_subscription))
    app.add_handler(CommandHandler('help', cmd_help))
    app.add_handler(CommandHandler('myid', cmd_myid))
    app.add_handler(CommandHandler('admin', cmd_admin))
    for name in LEGACY_COMMANDS:
        app.add_handler(CommandHandler(name, legacy(name)))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    return app


PUBLIC_COMMANDS = (
    ('start', 'Open the dashboard'),
    ('dashboard', 'System status and menu'),
    ('alerts', 'Latest alerts'),
    ('critical', 'Critical events only'),
    ('search', 'Search events'),
    ('watchlist', 'Manage your watchlist'),
    ('settings', 'Alerts, assets, priority'),
    ('subscription', 'Plan and expiry'),
    ('help', 'How NeuroPulse works'),
    ('myid', 'Show your Telegram id'),
)
