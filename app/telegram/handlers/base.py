"""Shared handler plumbing: context, guards, safe rendering.

Every user-facing entry point goes through `open_context()`, which resolves the
Telegram identity into a `bot_users` row, applies rate limiting and computes the
admin flag server-side. Handlers therefore never re-implement authorization.
"""
import logging
from dataclasses import dataclass, field

from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError

from .. import auth, formatters as fmt, keyboards as kb, subscription
from ..callbacks import parse as parse_callback

log = logging.getLogger(__name__)

AWAIT_KEY = 'np_await'


@dataclass
class Ctx:
    bot: object
    update: object
    tg: object
    user: dict = None
    admin: bool = False
    plan: object = None
    state: object = None
    cb: object = None
    notes: list = field(default_factory=list)

    @property
    def query(self):
        return getattr(self.update, 'callback_query', None)

    @property
    def message(self):
        return self.update.effective_message

    @property
    def repo(self):
        return self.bot.repo

    @property
    def config(self):
        return self.bot.config

    def feature(self, name):
        return auth.authorize_feature(self.user, name, self.plan, admin=self.admin)


async def answer(ctx, text=None, *, alert=False):
    query = ctx.query
    if query is None:
        return
    try:
        await query.answer(text=text, show_alert=alert)
    except (BadRequest, TelegramError):
        # Stale callback: Telegram rejects answers older than ~15 minutes.
        pass


async def open_context(bot, update, tg_context, *, cb=None):
    """Resolve identity + entitlements. Returns None when the update must be dropped."""
    tg_user = update.effective_user
    if tg_user is None or getattr(tg_user, 'is_bot', False):
        return None
    admin = auth.is_admin(tg_user.id, bot.config)
    if not bot.rate.allow(tg_user.id) and not admin:
        ctx = Ctx(bot, update, tg_context, admin=admin)
        await answer(ctx, fmt.RATE_TEXT, alert=False)
        return None
    chat = update.effective_chat
    user = bot.repo.upsert_user(
        tg_user.id,
        chat_id=getattr(chat, 'id', None),
        username=tg_user.username or '',
        first_name=tg_user.first_name or '',
        last_name=tg_user.last_name or '',
        language_code=tg_user.language_code or '',
        default_plan=bot.config.default_plan,
        trial_days=bot.config.trial_days,
    )
    ctx = Ctx(bot, update, tg_context, user=user, admin=admin, cb=cb)
    ctx.plan = subscription.effective_plan(user, bot.config)
    ctx.state = subscription.subscription_state(user, default_plan=bot.config.default_plan)
    access = auth.authorize_user(user, admin=admin)
    if not access:
        await answer(ctx, fmt.BANNED_TEXT, alert=True)
        await safe_reply(ctx, fmt.BANNED_TEXT)
        return None
    return ctx


async def safe_reply(ctx, text, rows=None, *, preview=False):
    try:
        await ctx.message.reply_text(text, parse_mode=ParseMode.HTML,
                                     reply_markup=kb.markup(rows),
                                     disable_web_page_preview=not preview)
        return True
    except Forbidden:
        ctx.repo.set_status(ctx.user['id'], 'BLOCKED') if ctx.user else None
        return False
    except TelegramError as exc:
        log.warning('Reply failed: %s', type(exc).__name__)
        return False


async def render(ctx, text, rows=None, *, preview=False):
    """Edit in place for callbacks, reply for commands. Never raises."""
    markup = kb.markup(rows)
    query = ctx.query
    if query is not None:
        try:
            await query.edit_message_text(text=text, parse_mode=ParseMode.HTML,
                                          reply_markup=markup,
                                          disable_web_page_preview=not preview)
            return True
        except BadRequest as exc:
            if 'not modified' in str(exc).lower():
                return True
            log.info('Falling back to a new message: %s', type(exc).__name__)
        except TelegramError as exc:
            log.warning('Edit failed: %s', type(exc).__name__)
    return await safe_reply(ctx, text, rows, preview=preview)


async def deny_feature(ctx, feature):
    await answer(ctx, '🔒 Upgrade required', alert=True)
    await render(ctx, fmt.render_upgrade(feature, ctx.plan),
                 kb.back_home([[kb.button('💳 Subscription', 'subscription', 'view')]]))


def set_await(ctx, kind, payload=None):
    if ctx.tg is not None and getattr(ctx.tg, 'user_data', None) is not None:
        ctx.tg.user_data[AWAIT_KEY] = {'kind': kind, 'payload': payload}


def pop_await(tg_context):
    if tg_context is None or getattr(tg_context, 'user_data', None) is None:
        return None
    return tg_context.user_data.pop(AWAIT_KEY, None)


def read_callback(update):
    """Parse callback data; None means malformed or stale and must be rejected."""
    query = getattr(update, 'callback_query', None)
    if query is None:
        return None
    return parse_callback(query.data)
