"""Admin area.

Completely separate from the user area: its own namespace, its own screens, and
an authorization check on EVERY entry point (the dispatcher already rejects
non-admins, this is deliberate defence in depth). Admin identity comes from
BotConfig (env), never from callback data, so callback spoofing cannot work.
"""
import logging

from .. import auth, callbacks as cb, formatters as fmt, keyboards as kb, logbus, subscription
from .base import answer, render, set_await

log = logging.getLogger(__name__)
ROUTES = {}

PLAN_EMOJI = {'FREE': '🆓', 'PRO': '💎', 'ELITE': '👑'}
USER_FILTERS = ('all', 'active', 'paid', 'expiring', 'banned', 'expired')
LOG_FILTERS = {'all': (None, None), 'errors': (('ERROR', 'CRITICAL'), None),
               'warn': (('WARNING',), None), 'info': (('INFO',), None),
               'ai': (None, 'ai'), 'telegram': (None, 'telegram'), 'sources': (None, 'sources')}


def route(action):
    def wrap(fn):
        async def guarded(ctx):
            # Server-side re-check: an admin screen never renders for a plain user.
            if not auth.is_admin(ctx.user.get('telegram_user_id'), ctx.config):
                await answer(ctx, fmt.DENIED_TEXT, alert=True)
                log.warning('Blocked admin callback %s from user %s', action,
                            ctx.user.get('telegram_user_id'))
                return
            return await fn(ctx)
        ROUTES[(cb.NS_ADMIN, action)] = guarded
        return guarded
    return wrap


def _decorate(rows):
    for row in rows:
        row['plan_emoji'] = PLAN_EMOJI.get(str(row.get('plan') or 'FREE').upper(), '🎫')
    return rows


@route('home')
async def home(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_home(ctx.bot.monitor.admin_summary()), kb.admin_home())


# ---------------------------------------------------------------------- users
@route('users')
async def users(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_users(ctx.repo.user_counts()), kb.admin_users())


@route('ulist')
async def user_list(ctx):
    name = (ctx.cb.arg(0) or 'all').lower()
    if name not in USER_FILTERS:
        name = 'all'
    page = ctx.cb.arg_int(1, 1, minimum=1, maximum=500)
    size = ctx.config.admin_page_size
    rows, total = ctx.repo.list_users(name, offset=(page - 1) * size, limit=size)
    info = fmt.paginate(total, page, size)
    if info.page != page:
        rows, total = ctx.repo.list_users(name, offset=info.offset, limit=size)
    rows = _decorate(rows)
    await answer(ctx)
    await render(ctx, fmt.render_admin_user_list(name.title(), rows, info),
                 kb.admin_user_list(rows, info, name))


def _profile(ctx, user_id):
    user = ctx.repo.get_user(user_id)
    if not user:
        return None
    state = subscription.subscription_state(user, default_plan=ctx.config.default_plan)
    profile = dict(user)
    profile['sub_status'] = state.status
    profile['alerts_today'] = ctx.repo.sent_today(user['id'])
    profile['watchlist'] = len(ctx.repo.watchlist(user['id']))
    return profile


@route('user')
async def user_detail(ctx):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    profile = _profile(ctx, user_id) if user_id else None
    if not profile:
        return await answer(ctx, '👤 User not found.', alert=True)
    await answer(ctx)
    await render(ctx, fmt.render_admin_user(profile),
                 kb.admin_user(user_id, banned=str(profile.get('status')).upper() == 'BANNED'))


@route('usearch')
async def user_search(ctx):
    set_await(ctx, 'admin_user_search')
    await answer(ctx)
    await render(ctx, '🔎 <b>Search users</b>\n' + fmt.HR +
                 '\nSend a username, a first name or a numeric Telegram ID.',
                 kb.admin_back())


async def run_user_search(ctx, term):
    rows = _decorate(ctx.repo.search_users(term, limit=ctx.config.admin_page_size))
    info = fmt.paginate(len(rows), 1, max(1, len(rows) or 1))
    await render(ctx, fmt.render_admin_user_list(f'Search: {fmt.clip(term, 30)}', rows, info),
                 kb.admin_user_list(rows, info, 'all'))


@route('uplan')
async def user_plan(ctx):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    if not user_id:
        return await answer(ctx, '⚠️ Bad target.', alert=True)
    await answer(ctx)
    await render(ctx, '💳 <b>Change plan</b>\n' + fmt.HR + '\nPick the new plan for this user.',
                 kb.admin_user_plan(user_id, list(ctx.config.plans.values())))


@route('usetplan')
async def user_set_plan(ctx):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    code = (ctx.cb.arg(1) or '').upper()
    if not user_id or code not in ctx.config.plans:
        return await answer(ctx, '⚠️ Unknown plan.', alert=True)
    spec = ctx.config.plan(code)
    ctx.repo.set_plan(user_id, code, days=spec.duration_days or None, amount=spec.price,
                      admin_id=ctx.user.get('telegram_user_id'), source='admin')
    ctx.repo.log_admin_action(ctx.user.get('telegram_user_id'), 'set_plan',
                              target_type='user', target_id=user_id, payload={'plan': code})
    ctx.bot.log_event('INFO', f'Admin set plan {code} for user #{user_id}')
    await answer(ctx, f'✅ Plan set to {code}.')
    await user_detail(ctx)


@route('uextend')
async def user_extend(ctx):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    if not user_id:
        return await answer(ctx, '⚠️ Bad target.', alert=True)
    await answer(ctx)
    await render(ctx, '⏰ <b>Extend subscription</b>\n' + fmt.HR + '\nChoose how long to add.',
                 kb.admin_user_extend(user_id))


@route('udays')
async def user_add_days(ctx):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    days = ctx.cb.arg_int(1, 0, minimum=1, maximum=3650)
    if not user_id or not days:
        return await answer(ctx, '⚠️ Bad input.', alert=True)
    ctx.repo.extend(user_id, days, admin_id=ctx.user.get('telegram_user_id'))
    ctx.repo.log_admin_action(ctx.user.get('telegram_user_id'), 'extend', target_type='user',
                              target_id=user_id, payload={'days': days})
    ctx.bot.log_event('INFO', f'Admin extended user #{user_id} by {days}d')
    await answer(ctx, f'✅ +{days} days.')
    await user_detail(ctx)


async def _set_status(ctx, status, message):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    if not user_id:
        return await answer(ctx, '⚠️ Bad target.', alert=True)
    ctx.repo.set_status(user_id, status)
    ctx.repo.log_admin_action(ctx.user.get('telegram_user_id'), status.lower(),
                              target_type='user', target_id=user_id)
    ctx.bot.log_event('WARNING', f'Admin set status {status} for user #{user_id}')
    await answer(ctx, message)
    await user_detail(ctx)


@route('uban')
async def user_ban(ctx):
    await _set_status(ctx, 'BANNED', '🚫 User banned.')


@route('uunban')
async def user_unban(ctx):
    await _set_status(ctx, 'ACTIVE', '✅ User restored.')


@route('ualerts')
async def user_alerts(ctx):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    counts = ctx.repo.user_delivery_counts(user_id) if user_id else {}
    body = fmt.Body()
    body.add(f'🔔 <b>Deliveries for user #{fmt.esc(user_id)}</b>')
    body.rule()
    if not counts:
        body.add('No delivery recorded.')
    for status, count in counts.items():
        body.add(f'{fmt.esc(status)}: <b>{fmt.esc(count)}</b>')
    await answer(ctx)
    await render(ctx, body.text(), kb.admin_back([[kb.button('◀ Profile', cb.NS_ADMIN, 'user',
                                                             str(user_id))]]))


@route('uactivity')
async def user_activity(ctx):
    user_id = ctx.cb.arg_int(0, 0, minimum=1)
    actions = ctx.repo.admin_actions(target_id=user_id, limit=10) if user_id else []
    subs = ctx.repo.user_subscriptions(user_id, limit=5) if user_id else []
    body = fmt.Body()
    body.add(f'📜 <b>Activity for user #{fmt.esc(user_id)}</b>')
    body.rule()
    body.add('<b>Subscriptions</b>')
    if not subs:
        body.add('none')
    for sub in subs:
        body.add(f'{fmt.esc(sub["plan"])} · {fmt.esc(sub["status"])} · '
                 f'{fmt.esc(fmt.stamp(sub["started_at"]))} → {fmt.esc(fmt.stamp(sub["expires_at"], "—"))}')
    body.rule()
    body.add('<b>Admin actions</b>')
    if not actions:
        body.add('none')
    for action in actions:
        body.add(f'{fmt.esc(fmt.stamp(action["created_at"]))} · {fmt.esc(action["action"])}')
    await answer(ctx)
    await render(ctx, body.text(), kb.admin_back([[kb.button('◀ Profile', cb.NS_ADMIN, 'user',
                                                             str(user_id))]]))


# --------------------------------------------------------------- paid / money
@route('paid')
async def paid(ctx):
    page = ctx.cb.arg_int(0, 1, minimum=1, maximum=500)
    size = ctx.config.admin_page_size
    prices = {code: spec.price for code, spec in ctx.config.plans.items() if spec.price}
    summary = ctx.repo.paying_summary(prices)
    rows, total = ctx.repo.paid_rows(offset=(page - 1) * size, limit=size)
    info = fmt.paginate(total, page, size)
    for row in rows:
        row['plan_emoji'] = PLAN_EMOJI.get(str(row.get('plan') or '').upper(), '💎')
    await answer(ctx)
    await render(ctx, fmt.render_admin_paying(summary, rows, info), kb.admin_paid(info))


# --------------------------------------------------------------- ops panels
@route('live')
async def live(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_live(ctx.bot.monitor.snapshot()), kb.admin_live())


@route('models')
async def models(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_models(ctx.bot.monitor.models()), kb.admin_models())


@route('keys')
async def keys(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_keys(ctx.bot.monitor.keys()), kb.admin_models())


@route('perf')
async def performance(ctx):
    try:
        rows = ctx.bot.db.performance_report()
    except Exception:
        rows = []
    body = fmt.Body()
    body.add('📊 <b>Model performance</b>')
    body.rule()
    if not rows:
        body.add('No evaluated prediction yet.')
    for row in sorted(rows, key=lambda r: -(r.get('total') or 0))[:15]:
        body.add(f'{fmt.esc(row.get("stage"))} · <b>{fmt.esc(fmt.clip(row.get("model"), 34))}</b>')
        body.add(f'    n={fmt.esc(row.get("total"))} · accuracy={float(row.get("accuracy") or 0):.1%}'
                 f' · score={float(row.get("avg_score") or 0):.2f}')
    await answer(ctx)
    await render(ctx, body.text(), kb.admin_models())


@route('events')
async def events(ctx):
    page = ctx.cb.arg_int(0, 1, minimum=1, maximum=1000)
    size = ctx.config.admin_page_size
    rows, total = ctx.repo.events_page(offset=(page - 1) * size, limit=size)
    info = fmt.paginate(total, page, size)
    if info.page != page:
        rows, total = ctx.repo.events_page(offset=info.offset, limit=size)
    await answer(ctx)
    await render(ctx, fmt.render_admin_events(rows, info), kb.admin_events(rows, info))


@route('event')
async def event(ctx):
    event_id = ctx.cb.arg_int(0, 0, minimum=1)
    detail = ctx.repo.event_detail(event_id) if event_id else None
    if not detail:
        return await answer(ctx, '📰 Event not found.', alert=True)
    body = fmt.Body()
    body.add(fmt.render_event(detail, section='overview'))
    body.rule()
    body.add(f'🔔 Alerts emitted: <b>{fmt.esc(detail.get("alerts", 0))}</b> · '
             f'Analysis: <b>{fmt.esc(detail.get("analysis_id") or "—")}</b>')
    await answer(ctx)
    await render(ctx, body.text(), kb.admin_event(event_id))


@route('alerts')
async def alerts(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_alert_monitor(ctx.repo.alert_monitor()), kb.admin_alerts())


@route('logs')
async def logs(ctx):
    name = (ctx.cb.arg(0) or 'all').lower()
    if name not in LOG_FILTERS:
        name = 'all'
    page = ctx.cb.arg_int(1, 1, minimum=1, maximum=500)
    levels, category = LOG_FILTERS[name]
    size = ctx.config.log_page_size
    # Flush the in-memory buffer first so the panel shows the newest lines.
    logbus.flush_to_repo(ctx.bot.log_handler, ctx.repo, max_rows=ctx.config.log_max_rows)
    rows, total = ctx.repo.logs(levels=levels, category=category,
                                offset=(page - 1) * size, limit=size)
    info = fmt.paginate(total, page, size)
    if info.page != page:
        rows, total = ctx.repo.logs(levels=levels, category=category,
                                    offset=info.offset, limit=size)
    await answer(ctx)
    await render(ctx, fmt.render_admin_logs(rows, info, level=name.upper()),
                 kb.admin_logs(info, name))


@route('analytics')
async def analytics(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_analytics(ctx.bot.monitor.analytics()), kb.admin_simple())


@route('system')
async def system(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_admin_system(ctx.bot.monitor.system_info()), kb.admin_simple())
