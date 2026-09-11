"""User area: dashboard, alerts, events, search, watchlist, settings, help."""
import logging

from .. import callbacks as cb, formatters as fmt, keyboards as kb, subscription
from ..config import (F_ADVANCED, F_CUSTOM_FILTERS, F_FULL_ANALYSIS, F_RELATED, F_SEARCH,
                      F_WATCHLIST)
from .base import answer, deny_feature, render, set_await

log = logging.getLogger(__name__)
ROUTES = {}


def route(ns, action):
    def wrap(fn):
        ROUTES[(ns, action)] = fn
        return fn
    return wrap


# ------------------------------------------------------------------ dashboard
def dashboard_context(ctx):
    repo, config = ctx.repo, ctx.config
    try:
        snapshot = ctx.bot.monitor.snapshot()
    except Exception:
        snapshot = {}
    components = {c['name']: c for c in (snapshot.get('components') or [])}
    ingestion = components.get('Ingestion', {})
    database = components.get('Database', {})
    system_state = 'ok'
    if database.get('state') == 'down':
        system_state = 'down'
    elif ingestion.get('state') in {'warn', 'down'}:
        system_state = 'warn'
    try:
        alerts_today = repo.sent_today(ctx.user['id']) if config.fanout_enabled else repo.alerts_today()
    except Exception:
        alerts_today = 0
    watch_hits = 0
    try:
        watch_hits = sum(1 for row in repo.watchlist(ctx.user['id']) if row.get('last_hit_at'))
    except Exception:
        pass
    return {
        'system_state': system_state,
        'system_label': {'ok': 'Online', 'warn': 'Degraded', 'down': 'Impaired'}.get(system_state, 'Online'),
        'intel_label': 'Active' if ingestion.get('state') == 'ok' else
                       ('Catching up' if ingestion.get('state') == 'warn' else 'Idle'),
        'last_update': snapshot.get('last_news', '—'),
        'alerts_today': alerts_today,
        'badge': subscription.plan_badge(ctx.plan, ctx.state),
        'delayed': bool(ctx.plan.delay_minutes) and not ctx.plan.has('realtime'),
        'watch_hits': watch_hits,
    }


@route(cb.NS_DASHBOARD, 'home')
async def home(ctx):
    await answer(ctx)
    text = fmt.render_dashboard(dashboard_context(ctx))
    if ctx.state.status == subscription.STATUS_EXPIRED:
        text = fmt.render_expired(ctx.state) + '\n' + fmt.HR + '\n' + text
    await render(ctx, text, kb.main_menu(ctx.plan, admin=ctx.admin))


@route(cb.NS_NOOP, 'noop')
async def noop(ctx):
    await answer(ctx)


# --------------------------------------------------------------------- alerts
async def _alert_page(ctx, *, critical=False):
    page = ctx.cb.arg_int(0, 1, minimum=1, maximum=200) if ctx.cb else 1
    size = ctx.config.page_size
    priorities = ('CRITICAL', 'HIGH') if critical else None
    items, total = ctx.repo.recent_alerts(limit=size, offset=(page - 1) * size,
                                          only_priorities=priorities)
    info = fmt.paginate(total, page, size)
    if info.page != page:
        items, total = ctx.repo.recent_alerts(limit=size, offset=info.offset,
                                              only_priorities=priorities)
    title = '🔥 Critical Events' if critical else '📰 Latest Alerts'
    action = 'critical' if critical else 'latest'
    await answer(ctx)
    await render(ctx, fmt.render_alert_list(title, items, info,
                                           empty='No alert has been delivered yet.'),
                 kb.alert_list(items, info, action=action))


@route(cb.NS_ALERTS, 'latest')
async def latest(ctx):
    await _alert_page(ctx)


@route(cb.NS_ALERTS, 'critical')
async def critical(ctx):
    await _alert_page(ctx, critical=True)


@route(cb.NS_ALERTS, 'overview')
async def overview(ctx):
    await answer(ctx)
    data = ctx.repo.market_overview(24)
    await render(ctx, fmt.render_market_overview(data),
                 kb.back_home([[kb.button('🔄 Refresh', cb.NS_ALERTS, 'overview'),
                                kb.button('📰 Latest', cb.NS_ALERTS, 'latest', '1')]]))


# ---------------------------------------------------------------------- event
def _event_id(ctx):
    return ctx.cb.arg_int(0, 0, minimum=1) if ctx.cb else 0


async def _event_screen(ctx, section, *, page=1):
    event_id = _event_id(ctx)
    detail = ctx.repo.event_detail(event_id) if event_id else None
    if not detail:
        await answer(ctx, '🔎 Event not found.', alert=True)
        return
    watching = ctx.repo.is_watching(ctx.user['id'], 'EVENT', str(event_id))
    info = fmt.paginate(len(fmt.split_pages(detail.get('verdict') or '', 2600)), page, 1)
    await answer(ctx)
    await render(ctx, fmt.render_event(detail, section=section, page_info=info),
                 kb.event_actions(event_id, ctx.plan, watching=watching, section=section),
                 preview=section == 'sources')


@route(cb.NS_EVENT, 'view')
async def event_view(ctx):
    await _event_screen(ctx, 'overview')


@route(cb.NS_EVENT, 'full')
async def event_full(ctx):
    access = ctx.feature(F_FULL_ANALYSIS)
    if not access:
        return await deny_feature(ctx, F_FULL_ANALYSIS)
    await _event_screen(ctx, 'full', page=ctx.cb.arg_int(1, 1, minimum=1))


@route(cb.NS_EVENT, 'sources')
async def event_sources(ctx):
    await _event_screen(ctx, 'sources')


@route(cb.NS_EVENT, 'related')
async def event_related(ctx):
    access = ctx.feature(F_RELATED)
    if not access:
        return await deny_feature(ctx, F_RELATED)
    event_id = _event_id(ctx)
    items = ctx.repo.related_events(event_id, limit=ctx.config.page_size) if event_id else []
    info = fmt.paginate(len(items), 1, max(1, len(items) or 1))
    await answer(ctx)
    await render(ctx, fmt.render_alert_list(f'📊 Related to #{event_id}', items, info,
                                           empty='No comparable event found yet.'),
                 kb.back_home([[kb.button('◀ Back', cb.NS_EVENT, 'view', str(event_id))]]))


@route(cb.NS_EVENT, 'watch')
async def event_watch(ctx):
    access = ctx.feature(F_WATCHLIST)
    if not access:
        return await deny_feature(ctx, F_WATCHLIST)
    event_id = _event_id(ctx)
    detail = ctx.repo.event_detail(event_id) if event_id else None
    if not detail:
        return await answer(ctx, '🔎 Event not found.', alert=True)
    result = ctx.repo.add_watch(ctx.user['id'], 'EVENT', str(event_id),
                               label=fmt.clip(detail.get('title'), 100),
                               maximum=ctx.config.watchlist_max)
    if result and result.get('error') == 'limit':
        return await answer(ctx, f'👁 Watchlist is full ({ctx.config.watchlist_max}).', alert=True)
    await answer(ctx, '🔔 Watching this event.')
    await _event_screen(ctx, 'overview')


@route(cb.NS_EVENT, 'unwatch')
async def event_unwatch(ctx):
    event_id = _event_id(ctx)
    ctx.repo.remove_watch_value(ctx.user['id'], 'EVENT', str(event_id))
    await answer(ctx, '👁 Removed from watchlist.')
    await _event_screen(ctx, 'overview')


# --------------------------------------------------------------------- search
@route(cb.NS_SEARCH, 'open')
async def search_open(ctx):
    access = ctx.feature(F_SEARCH)
    if not access:
        return await deny_feature(ctx, F_SEARCH)
    set_await(ctx, 'search')
    await answer(ctx)
    await render(ctx, fmt.render_search_prompt(), kb.back_home())


async def run_search(ctx, term):
    access = ctx.feature(F_SEARCH)
    if not access:
        return await deny_feature(ctx, F_SEARCH)
    term = str(term or '').strip()[:64]
    if len(term) < 2:
        return await render(ctx, '🔎 Give me at least two characters.', kb.back_home())
    items = ctx.repo.search_events(term, limit=ctx.config.search_result_limit)
    info = fmt.paginate(len(items), 1, max(1, len(items) or 1))
    await render(ctx, fmt.render_search_results(term, items, info),
                 kb.alert_list(items, info, action='latest'))


# ------------------------------------------------------------------ watchlist
@route(cb.NS_WATCHLIST, 'open')
async def watchlist_open(ctx):
    access = ctx.feature(F_WATCHLIST)
    if not access:
        return await deny_feature(ctx, F_WATCHLIST)
    items = ctx.repo.watchlist(ctx.user['id'])
    await answer(ctx)
    await render(ctx, fmt.render_watchlist(items, limit=ctx.config.watchlist_max),
                 kb.watchlist(items, limit=ctx.config.watchlist_max))


@route(cb.NS_WATCHLIST, 'add')
async def watchlist_add(ctx):
    access = ctx.feature(F_WATCHLIST)
    if not access:
        return await deny_feature(ctx, F_WATCHLIST)
    set_await(ctx, 'watch_add')
    await answer(ctx)
    await render(ctx, '➕ <b>Add to watchlist</b>\n' + fmt.HR +
                 '\nSend a ticker (<code>BTC</code>), an entity (<code>Blockstream</code>) '
                 'or a keyword (<code>liquid hack</code>).', kb.back_home())


@route(cb.NS_WATCHLIST, 'del')
async def watchlist_del(ctx):
    watch_id = ctx.cb.arg_int(0, 0, minimum=1)
    removed = ctx.repo.remove_watch(ctx.user['id'], watch_id) if watch_id else False
    await answer(ctx, '🗑 Removed.' if removed else '⚠️ Entry not found.')
    await watchlist_open(ctx)


async def add_watch_value(ctx, raw):
    value = str(raw or '').strip()[:64]
    if len(value) < 2:
        return await render(ctx, '⚠️ Too short.', kb.back_home())
    kind = 'ASSET' if value.isalnum() and len(value) <= 6 and value.upper() == value else 'KEYWORD'
    result = ctx.repo.add_watch(ctx.user['id'], kind, value.upper() if kind == 'ASSET' else value,
                               maximum=ctx.config.watchlist_max)
    if result and result.get('error') == 'limit':
        return await render(ctx, f'👁 Watchlist is full ({ctx.config.watchlist_max}).',
                            kb.back_home())
    items = ctx.repo.watchlist(ctx.user['id'])
    await render(ctx, fmt.render_watchlist(items, limit=ctx.config.watchlist_max),
                 kb.watchlist(items, limit=ctx.config.watchlist_max))


# ------------------------------------------------------------------- settings
@route(cb.NS_SETTINGS, 'open')
async def settings_open(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_settings(ctx.user, ctx.plan, ctx.state),
                 kb.settings_menu(ctx.user, ctx.plan))


@route(cb.NS_SETTINGS, 'alerts')
async def settings_alerts(ctx):
    enabled = not bool(ctx.user.get('alerts_enabled', True))
    ctx.user = ctx.repo.set_fields(ctx.user['id'], alerts_enabled=enabled) or ctx.user
    await answer(ctx, '🔔 Alerts ON' if enabled else '🔕 Alerts OFF')
    await settings_open(ctx)


@route(cb.NS_SETTINGS, 'assets')
async def settings_assets(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_toggle_screen(
        '🪙 Assets', 'Pick the exposure you care about. Nothing selected means all assets. '
                     'Events with unknown exposure are never hidden.',
        ctx.user.get('preferred_assets'), kb.ASSET_LABELS), kb.settings_assets(ctx.user))


@route(cb.NS_SETTINGS, 'asset')
async def settings_asset_toggle(ctx):
    code = (ctx.cb.arg(0) or '').upper()
    if code not in {c for c, _ in kb.ASSET_LABELS} | {'ALL'}:
        return await answer(ctx, '⚠️ Unknown option.', alert=True)
    ctx.repo.toggle_in_list(ctx.user['id'], 'preferred_assets', code)
    ctx.user = ctx.repo.get_user(ctx.user['id']) or ctx.user
    await answer(ctx)
    await settings_assets(ctx)


@route(cb.NS_SETTINGS, 'types')
async def settings_types(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_toggle_screen(
        '📂 Event Types', 'Choose the categories you want. Nothing selected means all.',
        ctx.user.get('preferred_event_types'), kb.TYPE_LABELS), kb.settings_types(ctx.user))


@route(cb.NS_SETTINGS, 'type')
async def settings_type_toggle(ctx):
    code = (ctx.cb.arg(0) or '').upper()
    if code not in {c for c, _ in kb.TYPE_LABELS} | {'ALL'}:
        return await answer(ctx, '⚠️ Unknown option.', alert=True)
    ctx.repo.toggle_in_list(ctx.user['id'], 'preferred_event_types', code)
    ctx.user = ctx.repo.get_user(ctx.user['id']) or ctx.user
    await answer(ctx)
    await settings_types(ctx)


@route(cb.NS_SETTINGS, 'regions')
async def settings_regions(ctx):
    access = ctx.feature(F_CUSTOM_FILTERS)
    if not access:
        return await deny_feature(ctx, F_CUSTOM_FILTERS)
    await answer(ctx)
    await render(ctx, fmt.render_toggle_screen(
        '🌍 Regions', 'Regional focus. Nothing selected means global coverage.',
        ctx.user.get('regions'), kb.REGION_LABELS), kb.settings_regions(ctx.user))


@route(cb.NS_SETTINGS, 'region')
async def settings_region_toggle(ctx):
    access = ctx.feature(F_CUSTOM_FILTERS)
    if not access:
        return await deny_feature(ctx, F_CUSTOM_FILTERS)
    code = (ctx.cb.arg(0) or '').upper()
    if code not in {c for c, _ in kb.REGION_LABELS} | {'ALL'}:
        return await answer(ctx, '⚠️ Unknown option.', alert=True)
    ctx.repo.toggle_in_list(ctx.user['id'], 'regions', code)
    ctx.user = ctx.repo.get_user(ctx.user['id']) or ctx.user
    await answer(ctx)
    await settings_regions(ctx)


@route(cb.NS_SETTINGS, 'priority')
async def settings_priority(ctx):
    await answer(ctx)
    note = (f'Your plan delivers from <b>{ctx.plan.min_priority}</b> upward. '
            'A stricter choice always wins.')
    await render(ctx, fmt.render_toggle_screen('🔥 Minimum Priority', note,
                                              [ctx.user.get('min_priority') or ''],
                                              kb.PRIORITY_LABELS),
                 kb.settings_priority(ctx.user))


@route(cb.NS_SETTINGS, 'setpriority')
async def settings_set_priority(ctx):
    code = (ctx.cb.arg(0) or '').upper()
    valid = {c for c, _ in kb.PRIORITY_LABELS} | {'DEFAULT'}
    if code not in valid:
        return await answer(ctx, '⚠️ Unknown option.', alert=True)
    ctx.user = ctx.repo.set_fields(ctx.user['id'],
                                  min_priority='' if code == 'DEFAULT' else code) or ctx.user
    await answer(ctx, '✅ Saved.')
    await settings_priority(ctx)


@route(cb.NS_SETTINGS, 'language')
async def settings_language(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_toggle_screen('🌐 Language',
                                              'Interface language for menus.',
                                              [ctx.user.get('language') or 'en'],
                                              kb.LANGUAGE_LABELS),
                 kb.settings_language(ctx.user))


@route(cb.NS_SETTINGS, 'setlang')
async def settings_set_language(ctx):
    code = (ctx.cb.arg(0) or 'en').lower()
    if code not in {c for c, _ in kb.LANGUAGE_LABELS}:
        return await answer(ctx, '⚠️ Unsupported language.', alert=True)
    ctx.user = ctx.repo.set_fields(ctx.user['id'], language=code) or ctx.user
    await answer(ctx, '✅ Saved.')
    await settings_language(ctx)


@route(cb.NS_SETTINGS, 'advanced')
async def settings_advanced(ctx):
    access = ctx.feature(F_ADVANCED)
    if not access:
        return await deny_feature(ctx, F_ADVANCED)
    counts = ctx.repo.user_delivery_counts(ctx.user['id'])
    body = fmt.Body()
    body.add('🧠 <b>Advanced intelligence</b>')
    body.rule()
    body.add(f'Deliveries: {fmt.esc(", ".join(f"{k}={v}" for k, v in counts.items()) or "none yet")}')
    body.add(f'Plan floor: <b>{fmt.esc(ctx.plan.min_priority)}</b>')
    body.add(f'Effective floor: <b>{fmt.esc(subscription.min_priority_for(ctx.user, ctx.plan))}</b>')
    body.add(f'Watchlist entries: <b>{fmt.esc(len(ctx.repo.watchlist(ctx.user["id"])))}</b>')
    body.rule()
    body.add('ℹ️ Watchlist matches bypass your priority filter but not your daily cap.')
    await answer(ctx)
    await render(ctx, body.text(), kb.back_home([[kb.button('◀ Settings', cb.NS_SETTINGS, 'open')]]))


# --------------------------------------------------------------- subscription
@route(cb.NS_SUBSCRIPTION, 'view')
async def subscription_view(ctx):
    await answer(ctx)
    plans = list(ctx.config.plans.values())
    await render(ctx, fmt.render_subscription(ctx.state, ctx.plan, plans, admin=ctx.admin),
                 kb.subscription_menu(admin=ctx.admin))


@route(cb.NS_HELP, 'open')
async def help_open(ctx):
    await answer(ctx)
    await render(ctx, fmt.render_help(), kb.back_home())
