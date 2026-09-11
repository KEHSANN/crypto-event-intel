"""Telegram wiring for NeuroPulse: two plans, one access policy, one admin panel.

What lives here: python-telegram-bot glue only. Every decision (who may see
what, what to render, who gets pushed) is delegated to service.py, admin.py,
access_policy.py and views.py, which contain no Telegram imports and are unit
tested. Handlers therefore look boring on purpose.

Input rules enforced in this file:
  * a search runs only for the FIRST message after 🔎 Search is pressed; the bot
    holds a short-lived "waiting for a query" state per user (see ui_state.py),
    and plain text outside that state is never a query. No `<>` syntax exists.
  * a photo, document or text message is accepted as PRO payment proof only while
    the sender has an open PRO request; any shape is accepted, the admin verifies
  * every callback is signature-checked, de-duplicated, then re-authorized

Preserved from the previous implementation (nothing was rebuilt):
  * send_alert(text) with the same signature the pipeline outbox calls
  * the operator commands /status /stats /performance /last /keys, still limited
    to TELEGRAM_ALERT_CHAT_ID
"""
import logging
import re
from html import unescape

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from . import keyboards, views
from .admin import AdminService
from .callbacks import CallbackCodec, CallbackError
from .dispatcher import AlertDispatcher
from .idempotency import ActionGuard
from .membership import MembershipChecker
from .plans import (FEATURE_ADVANCED_INTELLIGENCE, FEATURE_CUSTOM_FILTERS, FEATURE_FULL_ANALYSIS,
                    FEATURE_NEWS_ALL, FEATURE_RELATED_EVENTS, FEATURE_SEARCH, FEATURE_SOURCES,
                    FEATURE_WATCHLIST, PLAN_PRO)
from .service import SCREEN_IGNORED, BotService

log = logging.getLogger(__name__)
TELEGRAM_LIMIT = 3900


class TelegramBot:
    def __init__(self, settings, db, router):
        self.s, self.db, self.router = settings, db, router
        self.app = Application.builder().token(settings.telegram_bot_token).build()
        # The bot subsystem only turns on when the repository supports it, so an
        # older Database keeps working with the legacy operator commands.
        self.enabled = bool(getattr(settings, 'bot_enabled', True)) and hasattr(db, 'upsert_bot_user')
        self.codec = CallbackCodec(settings.telegram_bot_token)
        self.membership = MembershipChecker(self.app.bot)
        self.service = BotService(settings, db, membership=self.membership) if self.enabled else None
        self.admin = AdminService(settings, db, router=router) if self.enabled else None
        self.dispatcher = AlertDispatcher(settings, db, sender=self.push) if self.enabled else None
        # Double taps on an inline button are acknowledged, not executed twice.
        self.guard = ActionGuard()
        self._register_operator_commands()
        if self.enabled:
            self._register_user_commands()

    # ---------------------------------------------------------------- wiring
    def _register_operator_commands(self):
        for name, method in [('status', self.cmd_status), ('stats', self.cmd_stats),
                             ('performance', self.cmd_performance), ('last', self.cmd_last),
                             ('keys', self.cmd_keys)]:
            async def restricted(update, context, handler=method):
                if not self.s.telegram_alert_chat_id or \
                        str(update.effective_chat.id) != str(self.s.telegram_alert_chat_id):
                    await update.effective_message.reply_text(
                        'This command is restricted to the configured alert chat.')
                    return
                await handler(update, context)
            self.app.add_handler(CommandHandler(name, restricted))

    def _register_user_commands(self):
        pairs = [('start', self.cmd_start), ('menu', self.cmd_start), ('news', self.cmd_news),
                 ('critical', self.cmd_critical), ('alerts', self.cmd_alerts),
                 ('search', self.cmd_search), ('watch', self.cmd_watch),
                 ('unwatch', self.cmd_unwatch), ('watchlist', self.cmd_watchlist),
                 ('filters', self.cmd_filters), ('intel', self.cmd_intel),
                 ('account', self.cmd_account), ('upgrade', self.cmd_upgrade),
                 ('requestpro', self.cmd_upgrade), ('settings', self.cmd_settings),
                 ('help', self.cmd_help),
                 ('contact', self.cmd_contact), ('support', self.cmd_contact),
                 ('admin', self.cmd_admin), ('user', self.cmd_user), ('pro', self.cmd_pro),
                 ('extend', self.cmd_extend), ('expire', self.cmd_expire),
                 ('ban', self.cmd_ban), ('unban', self.cmd_unban),
                 ('proconfig', self.cmd_proconfig)]
        for name, handler in pairs:
            self.app.add_handler(CommandHandler(name, self._safe(handler)))
        self.app.add_handler(CallbackQueryHandler(self._safe(self.on_callback)))
        # Free text and photos: the only two message shapes the product accepts.
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,
                                           self._safe(self.on_text)))
        self.app.add_handler(MessageHandler(filters.PHOTO, self._safe(self.on_photo)))
        # A payment proof often arrives as a file rather than a photo.
        self.app.add_handler(MessageHandler(filters.Document.ALL, self._safe(self.on_document)))

    def _safe(self, handler):
        """No stack trace, no exception text and no internal id ever reaches a user."""
        async def wrapper(update, context):
            try:
                await handler(update, context)
            except Exception as exc:
                log.exception('handler %s failed: %s', getattr(handler, '__name__', '?'),
                              type(exc).__name__)
                try:
                    await self._reply(update, '⚠️ Something went wrong. Try again in a moment.',
                                      keyboards.home_only())
                except Exception:
                    pass
        wrapper.__name__ = getattr(handler, '__name__', 'handler')
        return wrapper

    async def start(self):
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling(drop_pending_updates=True)
        if self.enabled:
            try:
                created = self.db.backfill_event_access(settings=self.s)
                if created:
                    log.info('Access index backfilled for %d historical event(s)', created)
            except Exception as exc:
                log.warning('access backfill skipped: %s', type(exc).__name__)

    async def stop(self):
        try:
            await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()
        except Exception:
            pass

    # ------------------------------------------------------------- transport
    def _markup(self, rows):
        """Turn keyboard specs into buttons, signing every callback payload."""
        if not rows:
            return None
        keyboard = []
        for row in rows:
            buttons = []
            for label, action, args in row:
                if action == 'url':
                    url = str(args[0] if args else '')
                    if not url.startswith(('http://', 'https://', 'tg://')):
                        continue
                    buttons.append(InlineKeyboardButton(label, url=url))
                    continue
                try:
                    buttons.append(InlineKeyboardButton(
                        label, callback_data=self.codec.encode(action, *args)))
                except CallbackError as exc:
                    log.warning('button dropped: %s', exc)
            if buttons:
                keyboard.append(buttons)
        return InlineKeyboardMarkup(keyboard) if keyboard else None

    @staticmethod
    def _shorten(text):
        """One message, never a half-open tag: fall back to plain text if long."""
        if len(text.encode('utf-16-le'))//2 <= TELEGRAM_LIMIT:
            return text, ParseMode.HTML
        plain = unescape(re.sub(r'<[^>]*>', '', text))
        while len(plain.encode('utf-16-le'))//2 > TELEGRAM_LIMIT-150:
            plain = plain[:-100]
        return plain+'\n[Shortened message.]', None

    async def send_alert(self, text):
        """Unchanged contract: the pipeline outbox still calls exactly this."""
        if not self.s.telegram_alert_chat_id:
            return False
        body, mode = self._shorten(text)
        try:
            await self.app.bot.send_message(chat_id=self.s.telegram_alert_chat_id, text=body,
                                           parse_mode=mode, disable_web_page_preview=True)
            return True
        except Exception as exc:
            log.warning('Telegram delivery unconfirmed: %s', type(exc).__name__)
            return False

    async def push(self, chat_id, text, keyboard=None, sticker=None):
        """Sender used by the alert dispatcher. At most one sticker per alert."""
        body, mode = self._shorten(text)
        try:
            if sticker:
                try:
                    await self.app.bot.send_sticker(chat_id=chat_id, sticker=sticker)
                except Exception as exc:
                    log.info('sticker skipped: %s', type(exc).__name__)
            await self.app.bot.send_message(chat_id=chat_id, text=body, parse_mode=mode,
                                           disable_web_page_preview=True,
                                           reply_markup=self._markup(keyboard))
            return True
        except Exception as exc:
            log.warning('push unconfirmed for one recipient: %s', type(exc).__name__)
            return False

    async def push_photo(self, chat_id, photo, caption='', keyboard=None):
        """Used for the payment screenshot on an admin review card."""
        body, mode = self._shorten(caption or '')
        try:
            await self.app.bot.send_photo(chat_id=chat_id, photo=photo, caption=body,
                                          parse_mode=mode, reply_markup=self._markup(keyboard))
            return True
        except Exception as exc:
            log.warning('photo push unconfirmed: %s', type(exc).__name__)
            return False

    async def push_document(self, chat_id, document, caption='', keyboard=None):
        """Used when a user attaches a file to a 📩 Contact Admin message."""
        body, mode = self._shorten(caption or '')
        try:
            await self.app.bot.send_document(chat_id=chat_id, document=document, caption=body,
                                             parse_mode=mode, reply_markup=self._markup(keyboard))
            return True
        except Exception as exc:
            log.warning('document push unconfirmed: %s', type(exc).__name__)
            return False

    async def _reply(self, update, text, keyboard=None):
        body, mode = self._shorten(text)
        markup = self._markup(keyboard)
        query = getattr(update, 'callback_query', None)
        if query is not None:
            try:
                await query.edit_message_text(body, parse_mode=mode, reply_markup=markup,
                                              disable_web_page_preview=True)
                return
            except Exception:
                pass
        await update.effective_message.reply_text(body, parse_mode=mode, reply_markup=markup,
                                                  disable_web_page_preview=True)

    async def _screen(self, update, screen):
        """Render a service Screen (text + its own keyboard)."""
        await self._reply(update, screen.text, screen.keyboard or keyboards.home_only())

    # ----------------------------------------------------------------- gates
    def _context(self, update):
        user = update.effective_user
        chat = update.effective_chat
        return self.service.context(user.id, chat_id=chat.id if chat else user.id,
                                    username=user.username or '', first_name=user.first_name or '',
                                    language_code=getattr(user, 'language_code', '') or '')

    async def _enter(self, update, feature=None, admin=False):
        """Returns a UserContext, or None when a gate already replied."""
        ctx = self._context(update)
        gate = await self.service.guard(ctx, feature=feature, admin=admin)
        if gate is not None:
            await self._reply(update, gate.message, gate.keyboard or keyboards.home_only())
            return None
        return ctx

    @staticmethod
    def _args(context):
        return list(getattr(context, 'args', None) or [])

    # ------------------------------------------------------- user dashboards
    async def cmd_start(self, update, context):
        ctx = await self._enter(update)
        if ctx is None:
            return
        # Opening the dashboard leaves 📩 Contact Admin: the next plain message is
        # ordinary chat again, never an accidental support ticket.
        self.service.contact_close(ctx)
        self.db.bot_log('start', user_id=ctx.id, telegram_user_id=ctx.telegram_user_id)
        await self._reply(update, views.dashboard(ctx),
                          keyboards.dashboard(ctx.plan, ctx.is_admin))

    async def cmd_news(self, update, context, page=0):
        ctx = await self._enter(update)
        if ctx is None:
            return
        feed = self.service.news(ctx, page=page)
        text = views.news_page(feed['rows'], ctx.plan, page=page,
                               locked_count=feed['locked_count'],
                               page_size=self.service.page_size)
        # Event buttons open THAT event; pagination stays pagination.
        await self._reply(update, text,
                          keyboards.news_screen(feed['rows'], page, feed['has_next']))

    async def cmd_critical(self, update, context, page=0):
        ctx = await self._enter(update, feature=FEATURE_NEWS_ALL)
        if ctx is None:
            return
        feed = self.service.news(ctx, page=page, critical_only=True)
        await self._reply(update,
                          views.critical_page(feed['rows'], page=page,
                                              page_size=self.service.page_size),
                          keyboards.news_screen(feed['rows'], page, feed['has_next'],
                                                action='crit'))

    async def cmd_alerts(self, update, context):
        ctx = await self._enter(update)
        if ctx is None:
            return
        await self._reply(update, self.service.my_alerts(ctx), keyboards.home_only())

    async def cmd_search(self, update, context):
        """The 🔎 Search button and /search open the query input state.

        `/search BTC` stays supported for muscle memory, but nothing requires it:
        the button flow is the product.
        """
        ctx = await self._enter(update)
        if ctx is None:
            return
        term = ' '.join(self._args(context)).strip()
        if term:
            await self._screen(update, self.service.run_search(ctx, term))
            return
        await self._screen(update, self.service.search_open(ctx))

    async def _on_search_cancel(self, update):
        """Leaves the search state: the next plain message is ordinary chat again."""
        ctx = await self._enter(update)
        if ctx is None:
            return
        await self._screen(update, self.service.search_cancel(ctx))

    async def on_text(self, update, context):
        """One plain message: a query only while the search state is open."""
        message = update.effective_message
        text = getattr(message, 'text', '') or ''
        ctx = await self._enter(update)
        if ctx is None:
            return
        screen = self.service.search_message(ctx, text)
        if screen.kind != SCREEN_IGNORED:
            await self._screen(update, screen)
            return
        # Not a search. A message written in 📩 Contact Admin mode goes to the
        # administrator and nowhere else.
        if self.service.awaiting_contact(ctx):
            await self._send_contact(update, ctx, text=text)
            return
        # The other free-text input the product expects is payment evidence while a
        # PRO request is open: a hash, a link or an explanation.
        if self.service.awaiting_payment_proof(ctx):
            await self._submit_proof(update, ctx, text=text)
            return
        await self._reply(update, views.chat_nudge(),
                          keyboards.dashboard(ctx.plan, ctx.is_admin))

    async def on_photo(self, update, context):
        """A photo is only meaningful as payment proof for an open PRO request."""
        ctx = await self._enter(update)
        if ctx is None:
            return
        message = update.effective_message
        photos = getattr(message, 'photo', None) or []
        if not photos:
            return
        file_id = getattr(photos[-1], 'file_id', '')
        caption = getattr(message, 'caption', '') or ''
        if self.service.awaiting_contact(ctx):
            await self._send_contact(update, ctx, text=caption, file_reference=file_id,
                                     file_kind='photo')
            return
        await self._submit_proof(update, ctx, text=caption,
                                 file_reference=file_id, file_kind='photo')

    async def on_document(self, update, context):
        """A receipt sent as a file counts exactly as much as a screenshot."""
        ctx = await self._enter(update)
        if ctx is None:
            return
        message = update.effective_message
        document = getattr(message, 'document', None)
        file_id = getattr(document, 'file_id', '') if document is not None else ''
        if not file_id:
            return
        caption = getattr(message, 'caption', '') or ''
        if self.service.awaiting_contact(ctx):
            await self._send_contact(update, ctx, text=caption, file_reference=file_id,
                                     file_kind='document')
            return
        await self._submit_proof(update, ctx, text=caption,
                                 file_reference=file_id, file_kind='document')

    async def _submit_proof(self, update, ctx, text='', file_reference='', file_kind=''):
        """Store the evidence, answer the user, then page every admin."""
        screen, request = self.service.submit_proof(ctx, text=text,
                                                    file_reference=file_reference,
                                                    file_kind=file_kind)
        if screen.kind == SCREEN_IGNORED:
            await self._reply(update, views.chat_nudge(),
                              keyboards.dashboard(ctx.plan, ctx.is_admin))
            return
        await self._screen(update, screen)
        if request:
            await self._notify_admins(request)

    async def cmd_watch(self, update, context):
        ctx = await self._enter(update, feature=FEATURE_WATCHLIST)
        if ctx is None:
            return
        args = self._args(context)
        if not args:
            await self._reply(update, 'Send <code>/watch BTC</code> or '
                                      '<code>/watch project Cronos</code>.',
                              keyboards.home_only())
            return
        kind, value = ('ASSET', args[0]) if len(args) == 1 else (args[0].upper(), ' '.join(args[1:]))
        await self._reply(update, self.service.watch(ctx, kind, value), keyboards.home_only())

    async def cmd_unwatch(self, update, context):
        ctx = await self._enter(update, feature=FEATURE_WATCHLIST)
        if ctx is None:
            return
        args = self._args(context)
        if not args:
            await self._reply(update, 'Send <code>/unwatch BTC</code>.', keyboards.home_only())
            return
        kind, value = ('ASSET', args[0]) if len(args) == 1 else (args[0].upper(), ' '.join(args[1:]))
        await self._reply(update, self.service.unwatch(ctx, kind, value), keyboards.home_only())

    async def cmd_watchlist(self, update, context):
        ctx = await self._enter(update, feature=FEATURE_WATCHLIST)
        if ctx is None:
            return
        await self._reply(update, self.service.watchlist_view(ctx), keyboards.home_only())

    async def cmd_filters(self, update, context):
        ctx = await self._enter(update, feature=FEATURE_CUSTOM_FILTERS)
        if ctx is None:
            return
        await self._reply(update, self.service.set_filters(ctx, ' '.join(self._args(context))),
                          keyboards.home_only())

    async def cmd_intel(self, update, context):
        ctx = await self._enter(update, feature=FEATURE_ADVANCED_INTELLIGENCE)
        if ctx is None:
            return
        await self._reply(update, self.service.intelligence(ctx), keyboards.home_only())

    async def cmd_account(self, update, context):
        ctx = await self._enter(update)
        if ctx is None:
            return
        await self._reply(update, self.service.account(ctx), keyboards.home_only())

    async def cmd_upgrade(self, update, context):
        """💎 Request PRO: price, wallet and the payment steps, all from settings."""
        ctx = await self._enter(update)
        if ctx is None:
            return
        await self._screen(update, self.service.pro_overview(ctx))

    async def cmd_settings(self, update, context):
        ctx = await self._enter(update)
        if ctx is None:
            return
        await self._reply(update, '⚙️ <b>Settings</b>', keyboards.settings_menu(ctx.prefs, ctx.plan))

    async def cmd_help(self, update, context):
        ctx = await self._enter(update)
        if ctx is None:
            return
        await self._reply(update, views.help_text(ctx.plan), keyboards.home_only())

    # ----------------------------------------------------------- contact admin
    async def cmd_contact(self, update, context):
        """📩 Contact Admin: account, PRO, payment, technical or general support."""
        ctx = await self._enter(update)
        if ctx is None:
            return
        await self._screen(update, self.service.contact_open(ctx))

    async def _on_contact(self, update, step):
        ctx = await self._enter(update)
        if ctx is None:
            return
        if step == 'cancel':
            await self._screen(update, self.service.contact_cancel(ctx))
            return
        await self._screen(update, self.service.contact_open(ctx))

    async def _send_contact(self, update, ctx, text='', file_reference='', file_kind=''):
        """Answer the user first, then hand the message to the administrator."""
        screen, payload = self.service.contact_message(ctx, text=text,
                                                       file_reference=file_reference,
                                                       file_kind=file_kind)
        if screen.kind == SCREEN_IGNORED:
            await self._reply(update, views.chat_nudge(),
                              keyboards.dashboard(ctx.plan, ctx.is_admin))
            return
        await self._screen(update, screen)
        if payload:
            await self._forward_to_admins(payload)

    async def _forward_to_admins(self, payload):
        """Recipients come from the configured admin ids only, never from the user."""
        text = views.contact_admin_card(payload)
        reference = payload.get('file_reference') or ''
        kind = str(payload.get('file_kind') or '').lower()
        for admin_id in getattr(self.s, 'telegram_admin_ids', ()) or ():
            if reference and kind == 'photo' and await self.push_photo(admin_id, reference, text):
                continue
            if reference and kind == 'document' and \
                    await self.push_document(admin_id, reference, text):
                continue
            await self.push(admin_id, text)

    # ------------------------------------------------------- PRO request flow
    async def _on_pro(self, update, step):
        ctx = await self._enter(update)
        if ctx is None:
            return
        if step == 'submit':
            screen, request = self.service.pro_submit(ctx)
            await self._screen(update, screen)
            if request:
                await self._notify_admins(request)
            return
        if step == 'cancel':
            await self._screen(update, self.service.pro_cancel(ctx))
            return
        if step == 'info':
            await self._screen(update, self.service.pro_overview(ctx))
            return
        # 'paid' (and the legacy 'start'): open the request, then wait for proof.
        await self._screen(update, self.service.pro_paid(ctx))

    async def _notify_admins(self, request):
        """Every admin gets the review card, with the screenshot when present."""
        text, keyboard, _ = self.admin.pro_request_card(request['id'])
        for admin_id in getattr(self.s, 'telegram_admin_ids', ()) or ():
            if request.get('screenshot'):
                sent = await self.push_photo(admin_id, request['screenshot'], text, keyboard)
                if sent:
                    continue
            await self.push(admin_id, text, keyboard)

    async def _notify_decision(self, request, approved):
        chat_id = request.get('chat_id') or request.get('telegram_user_id')
        if not chat_id:
            return
        if approved:
            user = self.db.bot_user_by_id(request['user_id']) or {}
            text = views.pro_activated(request.get('granted_days'), user.get('expires_at'))
        else:
            text = views.pro_rejected(request.get('decision_note'))
        await self.push(chat_id, text, keyboards.home_only())

    # ------------------------------------------------------------ admin side
    async def cmd_admin(self, update, context):
        ctx = await self._enter(update, admin=True)
        if ctx is None:
            return
        text, keyboard = self.admin.home()
        await self._reply(update, text, keyboard)

    async def cmd_user(self, update, context):
        ctx = await self._enter(update, admin=True)
        if ctx is None:
            return
        args = self._args(context)
        if not args:
            await self._reply(update, 'Send <code>/user &lt;telegram_id|@username&gt;</code>.',
                              keyboards.ADMIN_MENU)
            return
        text, keyboard, _user = self.admin.user_card(args[0].lstrip('#'))
        await self._reply(update, text, keyboard)

    async def cmd_proconfig(self, update, context):
        """Admin-configurable PRO price / wallet / duration. Nothing is hardcoded."""
        ctx = await self._enter(update, admin=True)
        if ctx is None:
            return
        text, keyboard = self.admin.set_pro_settings(ctx.telegram_user_id,
                                                    ' '.join(self._args(context)))
        await self._reply(update, text, keyboard)

    async def _admin_action(self, update, context, action):
        ctx = await self._enter(update, admin=True)
        if ctx is None:
            return
        args = self._args(context)
        if not args:
            await self._reply(update, f'Send <code>/{action} &lt;telegram_id|@username&gt; '
                                      f'[days]</code>.', keyboards.ADMIN_MENU)
            return
        target = self.db.find_bot_user(args[0].lstrip('#'))
        if target is None:
            await self._reply(update, '❓ No such user.', keyboards.ADMIN_MENU)
            return
        days = args[1] if len(args) > 1 else None
        message = self.admin.act(ctx.telegram_user_id, action, target['id'], days)
        text, keyboard, _user = self.admin.user_card(f'#{target["id"]}')
        await self._reply(update, message+'\n\n'+text, keyboard)

    async def cmd_pro(self, update, context):
        await self._admin_action(update, context, 'pro_on')

    async def cmd_extend(self, update, context):
        await self._admin_action(update, context, 'extend')

    async def cmd_expire(self, update, context):
        await self._admin_action(update, context, 'expire')

    async def cmd_ban(self, update, context):
        await self._admin_action(update, context, 'ban')

    async def cmd_unban(self, update, context):
        await self._admin_action(update, context, 'unban')

    # -------------------------------------------------------------- callbacks
    async def on_callback(self, update, context):
        query = update.callback_query
        try:
            callback = self.codec.decode(query.data)
        except CallbackError as exc:
            # Forged or stale payload: acknowledged, never executed.
            log.warning('callback rejected: %s', exc)
            await query.answer('This button is no longer valid.', show_alert=False)
            return
        user = update.effective_user
        if not self.guard.first_time(getattr(user, 'id', 0), query.data):
            await query.answer('Already done.')
            return
        await query.answer()
        action = callback.action
        if action == 'menu':
            await self.cmd_start(update, context)
        elif action == 'news':
            await self.cmd_news(update, context, page=callback.int_arg(0))
        elif action == 'crit':
            await self.cmd_critical(update, context, page=callback.int_arg(0))
        elif action == 'alerts':
            await self.cmd_alerts(update, context)
        elif action == 'up':
            await self.cmd_upgrade(update, context)
        elif action == 'pro':
            await self._on_pro(update, callback.arg(0, 'start'))
        elif action == 'help':
            await self.cmd_help(update, context)
        elif action == 'sup':
            await self._on_contact(update, callback.arg(0, 'open'))
        elif action == 'acct':
            await self.cmd_account(update, context)
        elif action == 'wl':
            await self.cmd_watchlist(update, context)
        elif action == 'intel':
            await self.cmd_intel(update, context)
        elif action == 'search':
            if callback.arg(0) == 'cancel':
                await self._on_search_cancel(update)
            else:
                await self.cmd_search(update, context)
        elif action == 'set':
            await self.cmd_settings(update, context)
        elif action == 'chk':
            await self._on_membership_check(update)
        elif action == 'ev':
            await self._on_event(update, callback.int_arg(0))
        elif action == 'fa':
            await self._on_full_analysis(update, callback.int_arg(0))
        elif action == 'src':
            await self._on_sources(update, callback.int_arg(0))
        elif action == 'rel':
            await self._on_related(update, callback.int_arg(0))
        elif action in {'watch', 'unwatch'}:
            await self._on_watch(update, action, callback.arg(0, 'ASSET'), callback.arg(1))
        elif action == 'pref':
            await self._on_pref(update, callback.arg(0))
        elif action == 'adm':
            await self._on_admin(update, callback)
        else:
            await self._reply(update, '❓ Unknown action.', keyboards.home_only())

    async def _on_membership_check(self, update):
        """✅ Check Membership: a FRESH getChatMember call, never the cached verdict.

        The user has just joined, so the cache is exactly what must not be trusted
        here. force=True bypasses the TTL and asks Telegram again; access is granted
        in the same tap, with no restart of the bot.
        """
        ctx = self._context(update)
        gate = await self.service.membership_gate(ctx, force=True)
        if gate is None:
            await self._reply(update, '✅ Membership verified.\n\n'+views.dashboard(ctx),
                              keyboards.dashboard(ctx.plan, ctx.is_admin))
        else:
            await self._reply(update, gate.message, gate.keyboard or keyboards.home_only())

    async def _on_event(self, update, event_id):
        ctx = await self._enter(update)
        if ctx is None:
            return
        text, allowed, detail = self.service.event_view(ctx, event_id)
        if allowed:
            watched = self.db.is_watching(ctx.id, 'EVENT', str(event_id)) if ctx.is_pro else False
            keyboard = keyboards.event_actions(event_id, ctx.plan, watched=watched,
                                              has_sources=bool((detail or {}).get('sources')))
        else:
            keyboard = keyboards.locked_event()
        await self._reply(update, text, keyboard)

    async def _on_full_analysis(self, update, event_id):
        ctx = await self._enter(update, feature=FEATURE_FULL_ANALYSIS)
        if ctx is None:
            return
        await self._reply(update, self.service.full_analysis(ctx, event_id),
                          keyboards.event_actions(event_id, ctx.plan))

    async def _on_sources(self, update, event_id):
        ctx = await self._enter(update, feature=FEATURE_SOURCES)
        if ctx is None:
            return
        await self._reply(update, self.service.sources_view(ctx, event_id),
                          keyboards.event_actions(event_id, ctx.plan))

    async def _on_related(self, update, event_id):
        ctx = await self._enter(update, feature=FEATURE_RELATED_EVENTS)
        if ctx is None:
            return
        await self._reply(update, self.service.related_view(ctx, event_id),
                          keyboards.event_actions(event_id, ctx.plan))

    async def _on_watch(self, update, action, kind, value):
        ctx = await self._enter(update, feature=FEATURE_WATCHLIST)
        if ctx is None:
            return
        watching = action == 'watch'
        text = (self.service.watch(ctx, kind, value) if watching
                else self.service.unwatch(ctx, kind, value))
        # Back to the same event when the item IS an event; otherwise just home.
        keyboard = (keyboards.event_actions(value, ctx.plan, watched=watching)
                    if str(kind).upper() == 'EVENT' and str(value).isdigit()
                    else keyboards.home_only())
        await self._reply(update, text, keyboard)

    async def _on_pref(self, update, key):
        ctx = await self._enter(update)
        if ctx is None:
            return
        if key == 'filters':
            await self._on_filters_view(update, ctx)
            return
        prefs = self.service.toggle_pref(ctx, key)
        await self._reply(update, '⚙️ <b>Settings</b>', keyboards.settings_menu(prefs, ctx.plan))

    async def _on_filters_view(self, update, ctx):
        gate = self.service.feature_gate(ctx, FEATURE_CUSTOM_FILTERS)
        if gate is not None:
            await self._reply(update, gate.message, keyboards.home_only())
            return
        await self._reply(update, views.filters(self.db.bot_prefs(ctx.id)), keyboards.home_only())

    async def _on_admin(self, update, callback):
        ctx = await self._enter(update, admin=True)
        if ctx is None:
            return
        section = callback.arg(0, 'home')
        page = callback.int_arg(1)
        simple = {'home': self.admin.home, 'live': self.admin.live, 'models': self.admin.models,
                  'analytics': self.admin.analytics, 'procfg': self.admin.pro_settings}
        paged = {'users': self.admin.users, 'events': self.admin.events,
                 'alerts': self.admin.alerts, 'logs': self.admin.logs,
                 'preq': self.admin.pro_requests}
        if section in simple:
            text, keyboard = simple[section]()
            await self._reply(update, text, keyboard)
            return
        if section in paged:
            text, keyboard = paged[section](page)
            await self._reply(update, text, keyboard)
            return
        if section == 'pro':                      # legacy payload: PRO user list
            text, keyboard = self.admin.users(page, plan=PLAN_PRO)
            await self._reply(update, text, keyboard)
            return
        if section == 'user':
            text, keyboard, _user = self.admin.user_card(f'#{callback.int_arg(1)}')
            await self._reply(update, text, keyboard)
            return
        if section == 'activity':
            text, keyboard = self.admin.activity(callback.int_arg(1))
            await self._reply(update, text, keyboard)
            return
        if section == 'preqv':
            text, keyboard, _request = self.admin.pro_request_card(callback.int_arg(1))
            await self._reply(update, text, keyboard)
            return
        if section in {'capr', 'crej'}:
            text, keyboard = self.admin.confirm_request_action(section, callback.int_arg(1))
            await self._reply(update, text, keyboard)
            return
        if section in {'papr', 'prej'}:
            await self._on_decide(update, ctx, callback.int_arg(1), section == 'papr')
            return
        if section in {'cpro', 'cext', 'cexp', 'cban', 'cunban'}:
            text, keyboard = self.admin.confirm_user_action(section, callback.int_arg(1))
            await self._reply(update, text, keyboard)
            return
        if section in {'pro_on', 'pro_off', 'extend', 'expire', 'ban', 'unban'}:
            target = callback.int_arg(1)
            message = self.admin.act(ctx.telegram_user_id, section, target)
            text, keyboard, user = self.admin.user_card(f'#{target}')
            await self._reply(update, message+'\n\n'+text,
                              keyboard if user else keyboards.ADMIN_MENU)
            return
        await self._reply(update, '❓ Unknown admin section.', keyboards.ADMIN_MENU)

    async def _on_decide(self, update, ctx, request_id, approve):
        """Approve / reject a PRO request, then tell the user what happened."""
        try:
            text, keyboard, request = self.admin.decide_pro_request(
                ctx.telegram_user_id, request_id, approve)
        except PermissionError:
            await self._reply(update, '❓ Unknown command.', keyboards.home_only())
            return
        await self._reply(update, text, keyboard)
        if request and not request.get('already_decided'):
            await self._notify_decision(request, approve)

    # ------------------------------------------------- legacy operator views
    async def cmd_status(self, update, context):
        lines = [f'Poll: {self.s.poll_interval}s; triage batch <= {self.s.triage_batch_size}; '
                 f'Heavy threshold: {self.s.heavy_min_importance}',
                 f'AI HTTP attempts this cycle: {self.router.budget.attempts}/{self.router.budget.limit}',
                 'Triage sequential fallback: '+', '.join(m.name for m in self.s.triage_models),
                 'Heavy sequential fallback: '+', '.join(m.name for m in self.s.final_models)]
        if self.enabled:
            lines.append(f'Bot access policy: NORMAL <= importance '
                         f'{self.s.bot_normal_max_importance} and priority '
                         f'{self.s.bot_normal_max_priority}')
        await update.effective_message.reply_text('\n'.join(lines)[:3900])

    async def cmd_stats(self, update, context):
        await update.effective_message.reply_text('Pipeline totals:\n'+str(self.db.stats())+
                                                  '\nDurable queue:\n'+str(self.db.batch_stats()))

    async def cmd_keys(self, update, context):
        lines = []
        for name, keys in self.router.status().items():
            lines.append(name)
            for key in keys:
                lines.append(f"  #{key['index']}: available={key['available']} "
                             f"cooldown={key['cooldown_s']}s")
        await update.effective_message.reply_text('\n'.join(lines)[:3900] or 'No providers')

    async def cmd_performance(self, update, context):
        rows = self.db.performance_report()
        text = '\n'.join(f"{r['stage']} {r['model']}: n={r['total']} accuracy={r['accuracy']:.1%}"
                         for r in rows)
        await update.effective_message.reply_text(text[:3900] or 'No evaluated predictions yet.')

    async def cmd_last(self, update, context):
        lines = []
        for row in self.db.recent_analyses(5):
            result = row.final or row.stage5 or row.stage4 or {}
            lines.append(f"#{row.id} event {row.event_id} [{row.final_layer}] "+
                         str(result.get('verdict_summary', ''))[:500])
        await update.effective_message.reply_text('\n'.join(lines)[:3900] or 'No delivered alerts yet.')
