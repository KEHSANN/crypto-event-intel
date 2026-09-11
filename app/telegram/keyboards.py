"""Menu definitions as pure data: (label, action, args) rows.

bot.py turns these into InlineKeyboardMarkup. Keeping them here means the menus
are testable without importing python-telegram-bot, and the NORMAL menu can
never accidentally contain a PRO button: the rows are built from the plan.

UI conventions used everywhere in this file:
  * one emoji per label, always the same emoji for the same concept
  * at most two buttons per row, so nothing is truncated on a phone
  * every screen ends with a way back to the dashboard
Hiding a button is presentation only: every action re-checks access server-side.
"""
from __future__ import annotations

from . import stickers
from .plans import PLAN_PRO, normalize_plan

DASHBOARD = ('🏠 Dashboard', 'menu', ())
BACK_TO_ADMIN = ('🛡 Admin Panel', 'adm', ('home',))
REQUEST_PRO = ('💎 Request PRO', 'up', ())
CONTACT_ADMIN = ('📩 Contact Admin', 'sup', ())

# ---------------------------------------------------------------- dashboards
NORMAL_MENU = (
    (('📰 News', 'news', ('0',)), ('🔔 My Alerts', 'alerts', ('0',))),
    (('🔎 Search', 'search', ()), ('❓ Help', 'help', ())),
    (REQUEST_PRO,),
    (('⚙️ Settings', 'set', ()), ('👤 Account', 'acct', ())),
    (CONTACT_ADMIN,),
)

PRO_MENU = (
    (('📰 News', 'news', ('0',)), ('🚨 Critical', 'crit', ('0',))),
    (('🔎 Search', 'search', ()), ('🧠 Intelligence', 'intel', ())),
    (('👁 Watchlist', 'wl', ()), ('🔔 My Alerts', 'alerts', ('0',))),
    (('⚙️ Settings', 'set', ()), ('👤 Account', 'acct', ())),
    (CONTACT_ADMIN,),
)

ADMIN_MENU = (
    (('👥 Users', 'adm', ('users', '0')), ('💎 PRO Requests', 'adm', ('preq', '0'))),
    (('🤖 AI Models', 'adm', ('models',)), ('📡 Live System', 'adm', ('live',))),
    (('🚨 Alerts', 'adm', ('alerts', '0')), ('📋 Logs', 'adm', ('logs', '0'))),
    (('📊 Analytics', 'adm', ('analytics',)),),
    (DASHBOARD,),
)


def dashboard(plan, is_admin=False) -> tuple:
    rows = list(PRO_MENU if normalize_plan(plan) == PLAN_PRO else NORMAL_MENU)
    if is_admin:
        rows.append((('🛡 Admin Panel', 'adm', ('home',)),))
    return tuple(rows)


def home_only() -> tuple:
    """The default footer for any informational screen."""
    return ((DASHBOARD,),)


def membership_gate(channel_url) -> tuple:
    return (
        (('📢 Join Channel', 'url', (channel_url,)),),
        (('✅ Check Membership', 'chk', ()),),
    )


# ----------------------------------------------------------- contact admin
CANCEL_CONTACT = ('❌ Cancel', 'sup', ('cancel',))


def contact_admin() -> tuple:
    """While the bot waits for the message that goes to the administrator."""
    return ((CANCEL_CONTACT,), (DASHBOARD,))


def contact_admin_done() -> tuple:
    """After a message was forwarded: send another one, or go home."""
    return ((CONTACT_ADMIN,), (DASHBOARD,))


def news_pager(page, has_next, action='news') -> tuple:
    """Pagination only. Event buttons live in `news_events`, never in here."""
    row = []
    if page > 0:
        row.append(('⬅️ Previous', action, (str(page-1),)))
    if has_next:
        row.append(('Next ➡️', action, (str(page+1),)))
    rows = [tuple(row)] if row else []
    rows.append((DASHBOARD,))
    return tuple(rows)


# Telegram truncates long labels, so a label carries the id plus a short hint.
EVENT_LABEL_LIMIT = 22


def event_label(card, index=None) -> str:
    """`#24 Nasdaq` - a number the user can match to the list, plus a word.

    A bare `#24` is meaningless on its own, which is exactly what this replaces.
    """
    card = card or {}
    event_id = str(card.get('event_id') or '?')
    if card.get('locked'):
        return f'🔒 #{event_id}'
    hint = ' '.join(str(card.get('title') or '').split())
    if not hint:
        hint = stickers.type_label(card.get('event_type')).title()
    if len(hint) > EVENT_LABEL_LIMIT:
        hint = hint[:EVENT_LABEL_LIMIT].rstrip(' ,.;:-')+'…'
    prefix = f'{index}. ' if index else ''
    return f'{prefix}#{event_id} {hint}'.strip()


def news_events(cards, limit=5) -> tuple:
    """One button per visible event, and it opens THAT event.

    Locked teaser rows get no button: there is nothing they may open.
    """
    rows = []
    for card in list(cards or [])[:limit]:
        if card.get('locked'):
            continue
        event_id = card.get('event_id')
        if event_id in (None, ''):
            continue
        rows.append(((event_label(card), 'ev', (str(event_id),)),))
    return tuple(rows)


def news_screen(cards, page, has_next, action='news', limit=5) -> tuple:
    """Event buttons, then pagination, then Dashboard - three distinct groups."""
    return tuple(list(news_events(cards, limit))+list(news_pager(page, has_next, action)))


def event_actions(event_id, plan, watched=False, has_sources=True) -> tuple:
    """PRO-only buttons are simply absent for NORMAL, and re-checked on click."""
    rows = []
    if normalize_plan(plan) == PLAN_PRO:
        first = [('🧠 Full Analysis', 'fa', (str(event_id),))]
        if has_sources:
            first.append(('🌐 Sources', 'src', (str(event_id),)))
        rows.append(tuple(first))
        rows.append((
            ('🔻 Unwatch' if watched else '👁 Watch', 'unwatch' if watched else 'watch',
             ('EVENT', str(event_id))),
            ('🔗 Related', 'rel', (str(event_id),)),
        ))
    else:
        rows.append((REQUEST_PRO,))
    rows.append((DASHBOARD,))
    return tuple(rows)


def locked_event() -> tuple:
    return ((REQUEST_PRO,), (DASHBOARD,))


# -------------------------------------------------------------------- search
CANCEL_SEARCH = ('❌ Cancel', 'search', ('cancel',))


def search_prompt(plan=PLAN_PRO) -> tuple:
    """While waiting for a query the user needs exactly one escape hatch."""
    if normalize_plan(plan) == PLAN_PRO:
        return ((CANCEL_SEARCH,), (DASHBOARD,))
    return ((REQUEST_PRO,), (DASHBOARD,))


def search_screen(plan) -> tuple:
    """Historical name: the search screen IS the input prompt now."""
    return search_prompt(plan)


def search_results() -> tuple:
    return ((('🔎 New Search', 'search', ()),), (DASHBOARD,))


# -------------------------------------------------------------- PRO requests
PAID = ('✅ I Have Paid', 'pro', ('paid',))
CANCEL_PRO = ('❌ Cancel', 'pro', ('cancel',))


def pro_payment(configured=True) -> tuple:
    """The whole flow is two buttons: I paid, or forget it."""
    if not configured:
        return ((DASHBOARD,),)
    return ((PAID,), (CANCEL_PRO,), (DASHBOARD,))


def pro_proof() -> tuple:
    """While proof is expected: cancel, or look at the payment details again."""
    return ((CANCEL_PRO,), (('💎 Payment details', 'pro', ('info',)),), (DASHBOARD,))


def pro_upgrade(request=None, configured=True) -> tuple:
    """Historical name. PENDING means proof is expected, so show that keyboard."""
    if not configured:
        return ((DASHBOARD,),)
    return pro_proof() if request else pro_payment()


def pro_pending() -> tuple:
    return ((('❌ Cancel Request', 'pro', ('cancel',)),), (DASHBOARD,))


# --------------------------------------------------------------- admin panel
def admin_users_pager(page, has_next) -> tuple:
    row = []
    if page > 0:
        row.append(('⬅️ Prev', 'adm', ('users', str(page-1))))
    if has_next:
        row.append(('Next ➡️', 'adm', ('users', str(page+1))))
    rows = [tuple(row)] if row else []
    rows.append((BACK_TO_ADMIN,))
    return tuple(rows)


def admin_section_pager(section, page, has_next) -> tuple:
    row = []
    if page > 0:
        row.append(('⬅️ Prev', 'adm', (section, str(page-1))))
    if has_next:
        row.append(('Next ➡️', 'adm', (section, str(page+1))))
    rows = [tuple(row)] if row else []
    rows.append((BACK_TO_ADMIN,))
    return tuple(rows)


def admin_user_actions(user_id, is_pro=False, is_banned=False) -> tuple:
    """The plan-changing actions are first, and every one of them confirms."""
    uid = str(user_id)
    rows = []
    if is_pro:
        rows.append((('🕒 Extend PRO', 'adm', ('cext', uid)),
                     ('⏹ Expire PRO', 'adm', ('cexp', uid))))
    else:
        rows.append((('💎 Make PRO', 'adm', ('cpro', uid)),))
    rows.append((('✅ Unban User', 'adm', ('cunban', uid)),) if is_banned else
                (('🚫 Ban User', 'adm', ('cban', uid)),))
    rows.append((('📋 Recent Activity', 'adm', ('activity', uid)),))
    rows.append((('👥 Users', 'adm', ('users', '0')), BACK_TO_ADMIN))
    return tuple(rows)


def admin_confirm(action, user_id) -> tuple:
    """Two taps for anything that changes a plan or blocks an account."""
    uid = str(user_id)
    return (
        (('✅ Confirm', 'adm', (action, uid)), ('↩️ Cancel', 'adm', ('user', uid))),
    )


def admin_pro_requests(page, has_next, rows_ids=()) -> tuple:
    rows = []
    open_ids = [str(i) for i in rows_ids][:4]
    if open_ids:
        rows.append(tuple((f'#{i}', 'adm', ('preqv', i)) for i in open_ids))
    pager = []
    if page > 0:
        pager.append(('⬅️ Prev', 'adm', ('preq', str(page-1))))
    if has_next:
        pager.append(('Next ➡️', 'adm', ('preq', str(page+1))))
    if pager:
        rows.append(tuple(pager))
    rows.append((('⚙️ PRO Settings', 'adm', ('procfg',)),))
    rows.append((BACK_TO_ADMIN,))
    return tuple(rows)


def admin_pro_request_actions(request_id, decidable=True) -> tuple:
    rid = str(request_id)
    rows = []
    if decidable:
        rows.append((('✅ Approve PRO', 'adm', ('capr', rid)),
                     ('❌ Reject', 'adm', ('crej', rid))))
    rows.append((('💎 PRO Requests', 'adm', ('preq', '0')), BACK_TO_ADMIN))
    return tuple(rows)


def admin_request_confirm(action, request_id) -> tuple:
    rid = str(request_id)
    return (
        (('✅ Confirm', 'adm', (action, rid)), ('↩️ Cancel', 'adm', ('preqv', rid))),
    )


def admin_alerts_pager(page, has_next) -> tuple:
    rows = list(admin_section_pager('alerts', page, has_next))
    return (rows[0], (('📰 Events', 'adm', ('events', '0')),), *rows[1:]) if len(rows) > 1 else \
           ((('📰 Events', 'adm', ('events', '0')),), (BACK_TO_ADMIN,))


def settings_menu(prefs, plan) -> tuple:
    """Custom Filters live here for PRO; NORMAL only gets notification basics."""
    realtime = '🔔 Real-time: ON' if prefs.get('realtime_enabled', True) else '🔕 Real-time: OFF'
    stickers = '🎨 Stickers: ON' if prefs.get('stickers_enabled', True) else '🎨 Stickers: OFF'
    rows = [((realtime, 'pref', ('realtime',)),), ((stickers, 'pref', ('stickers',)),)]
    if normalize_plan(plan) == PLAN_PRO:
        rows.append((('🎛 Custom Filters', 'pref', ('filters',)),))
        rows.append((('🎚 Minimum Priority: '+str(prefs.get('min_priority') or 'LOW'),
                      'pref', ('minprio',)),))
    else:
        rows.append((REQUEST_PRO,))
    rows.append((DASHBOARD,))
    return tuple(rows)
