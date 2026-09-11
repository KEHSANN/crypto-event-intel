"""Admin panel. Authorization is TELEGRAM_ADMIN_IDS only, checked per action.

Everything shown here is read from the live database or the live provider router.
There is no static "all systems operational" text, no fabricated uptime and no
placeholder metric: if a number is unknown it is printed as unknown. Provider key
VALUES are never rendered, only their index and availability.

Each screen returns (text, keyboard) so the panel has one consistent navigation
model: a section always knows its own pager and its own way back. Every state
change asks for confirmation first, and every mutation re-checks the caller
against TELEGRAM_ADMIN_IDS even though the handler already gated it.
"""
from __future__ import annotations

from html import escape

from . import keyboards, pro_flow, views
from .plans import PLAN_PRO
from .views import RULE, Block

PAGE = 8


def _when(value):
    return views._when(value)


def _handle(user):
    if not user:
        return 'unknown'
    return '@'+user['username'] if user.get('username') else str(user.get('telegram_user_id') or '')


class AdminService:
    def __init__(self, settings, db, router=None):
        self.s = settings
        self.db = db
        self.router = router
        self.admin_ids = frozenset(int(x) for x in (getattr(settings, 'telegram_admin_ids', ()) or ()))

    # --------------------------------------------------------- authorization
    def is_admin(self, telegram_user_id) -> bool:
        try:
            return int(telegram_user_id) in self.admin_ids
        except (TypeError, ValueError):
            return False

    def _require_admin(self, actor):
        """Second, independent check: a handler bug must not become an escalation."""
        if not self.is_admin(actor):
            self.db.bot_log('admin_action_denied', telegram_user_id=actor, outcome='denied',
                            detail='non-admin attempted an admin mutation')
            raise PermissionError('admin only')

    # ------------------------------------------------------------------ home
    def home(self):
        health = self.db.bot_system_health()
        pending = self.db.count_pro_requests(pro_flow.STATUS_SUBMITTED)
        b = Block()
        b.add('🛡 <b>Admin Panel</b>')
        b.add(RULE)
        b.add(f'👥 Users <b>{health["users_total"]}</b>  ·  💎 PRO <b>{health["users_pro"]}</b>'
              f'  ·  🚫 Banned {health["users_banned"]}')
        b.add(f'💎 PRO requests waiting: <b>{pending}</b>')
        b.add(f'📰 Events <b>{health["events_total"]}</b> (24h {health["events_24h"]})'
              f'  ·  🧠 Analyses <b>{health["analyses_total"]}</b> (24h {health["analyses_24h"]})')
        b.add(f'🔔 Deliveries: pending {health["deliveries_pending"]} · '
              f'sent 24h {health["deliveries_sent_24h"]} · dead {health["deliveries_dead"]}')
        b.add(RULE)
        b.add('<i>Pick a section below.</i>')
        return (b.text(), keyboards.ADMIN_MENU)

    # ----------------------------------------------------------------- users
    def users(self, page=0, plan=None):
        page = max(0, int(page or 0))
        rows = self.db.list_bot_users(limit=PAGE+1, offset=page*PAGE, plan=plan)
        has_next = len(rows) > PAGE
        rows = rows[:PAGE]
        total = self.db.count_bot_users(plan)
        b = Block()
        b.add(('💎 <b>PRO Users</b>' if plan == PLAN_PRO else '👥 <b>Users</b>')+
              f'  ·  {total} total  ·  page {page+1}')
        b.add(RULE)
        if not rows:
            b.add('No user in this view.')
        for user in rows:
            badge = '💎 PRO' if user['plan'] == PLAN_PRO else '👤 NORMAL'
            if user['is_banned']:
                badge += ' 🚫'
            b.add(f'#{user["id"]} · {escape(_handle(user))} · {badge}')
            b.add(f'    🕐 seen {_when(user["last_seen_at"])}'+
                  (f' · ⏳ expires {_when(user["expires_at"])}' if user['expires_at'] else ''))
        b.add(RULE)
        b.add('Open one user: <code>/user &lt;telegram_id|@username|#id&gt;</code>')
        return (b.text(), keyboards.admin_users_pager(page, has_next))

    def user_card(self, needle):
        """Returns (text, keyboard, user). Keyboard is None when nothing matched."""
        user = self.db.find_bot_user(needle)
        if user is None:
            return ('❓ No such user.', keyboards.ADMIN_MENU, None)
        is_pro = user['plan'] == PLAN_PRO
        b = Block()
        b.add(f'👤 <b>{escape(_handle(user))}</b>')
        b.add(RULE)
        b.add(f'Plan: <b>{"💎 PRO" if is_pro else "👤 NORMAL"}</b>')
        b.add(f'PRO status: {"Active" if is_pro else "Inactive"}'+
              (f' · expires {_when(user["expires_at"])}' if user['expires_at'] else ''))
        if is_pro and user['activated_at']:
            b.add(f'Activated: {_when(user["activated_at"])}')
        if user['reference']:
            b.add(f'Reference: {escape(str(user["reference"])[:60])}')
        b.add(f'Banned: {"yes 🚫" if user["is_banned"] else "no"}  ·  Commands: {user["commands"]}')
        b.add(f'First seen: {_when(user["created_at"])}  ·  Last seen: {_when(user["last_seen_at"])}')
        b.add(f'<i>id #{user["id"]}</i>')
        return (b.text(),
                keyboards.admin_user_actions(user['id'], is_pro=is_pro,
                                             is_banned=bool(user['is_banned'])),
                user)

    def confirm_user_action(self, action, user_id):
        """⚠️ screen shown before any plan or ban change."""
        user = self.db.find_bot_user(f'#{int(user_id)}') or self.db.bot_user_by_id(user_id)
        if user is None:
            return ('❓ No such user.', keyboards.ADMIN_MENU)
        days = int(getattr(self.s, 'bot_pro_default_days', 30))
        labels = {
            'cpro': ('⚠️ <b>Confirm PRO activation?</b>', 'pro_on',
                     [f'User: {escape(_handle(user))}', f'Duration: {days} days']),
            'cext': ('⚠️ <b>Confirm PRO extension?</b>', 'extend',
                     [f'User: {escape(_handle(user))}', f'Extend by: {days} days']),
            'cexp': ('⚠️ <b>Expire PRO now?</b>', 'expire',
                     [f'User: {escape(_handle(user))}', 'The account returns to NORMAL.']),
            'cban': ('⚠️ <b>Ban this user?</b>', 'ban',
                     [f'User: {escape(_handle(user))}', 'They lose access to the bot.']),
            'cunban': ('⚠️ <b>Unban this user?</b>', 'unban',
                       [f'User: {escape(_handle(user))}', 'Access is restored.']),
        }
        if action not in labels:
            return ('❓ Unknown action.', keyboards.ADMIN_MENU)
        title, target, lines = labels[action]
        b = Block()
        b.add(title)
        b.add(RULE)
        for line in lines:
            b.add(line)
        return (b.text(), keyboards.admin_confirm(target, user['id']))

    def activity(self, user_id, limit=12):
        rows = self.db.recent_bot_logs(limit=limit, user_id=int(user_id))
        deliveries = self.db.deliveries_for_user(int(user_id), limit=5)
        b = Block()
        b.add(f'📋 <b>Recent Activity</b> · user #{int(user_id)}')
        b.add(RULE)
        if not rows:
            b.add('No recorded action.')
        for row in rows:
            b.add(f'{_when(row["created_at"])} · {escape(row["action"])} '
                  f'[{escape(row["outcome"])}] {escape(row["detail"] or "")[:80]}')
        if deliveries:
            b.add('')
            b.add('<b>Recent alerts received</b>')
            for row in deliveries:
                b.add(f'• #{row["event_id"]} {escape(str(row["title"] or "")[:60])} '
                      f'({row["priority"]}/{row["kind"]}, {row["status"]})')
        return (b.text(), keyboards.admin_user_actions(int(user_id)))

    # ---------------------------------------------------------- PRO requests
    def pro_requests(self, page=0, status=pro_flow.STATUS_SUBMITTED):
        page = max(0, int(page or 0))
        rows = self.db.list_pro_requests(status=status, limit=PAGE+1, offset=page*PAGE)
        has_next = len(rows) > PAGE
        rows = rows[:PAGE]
        waiting = self.db.count_pro_requests(pro_flow.STATUS_SUBMITTED)
        approved = self.db.count_pro_requests(pro_flow.STATUS_APPROVED)
        rejected = self.db.count_pro_requests(pro_flow.STATUS_REJECTED)
        b = Block()
        b.add(f'💎 <b>PRO Requests</b>  ·  page {page+1}')
        b.add(RULE)
        b.add(f'📨 waiting <b>{waiting}</b>  ·  ✅ approved {approved}  ·  ❌ rejected {rejected}')
        b.add(RULE)
        if not rows:
            b.add('Nothing waiting for review.')
        for request in rows:
            b.add(f'#{request["id"]} · {escape(_handle(request))} · '
                  f'{escape(pro_flow.price_text({"price": request["price_expected"], "currency": request["price_currency"], "duration_days": request["duration_days"]}))}')
            b.add(f'    {escape(pro_flow.status_label(request["status"]))} · '
                  f'🕐 {_when(request["submitted_at"] or request["created_at"])}')
        b.add(RULE)
        b.add('<i>Tap a request number to review it.</i>')
        return (b.text(), keyboards.admin_pro_requests(page, has_next,
                                                       [r['id'] for r in rows]))

    def pro_request_card(self, request_id):
        """Returns (text, keyboard, request). The screenshot is sent separately.

        Everything the user submitted is shown in FULL: a transaction hash is not a
        fixed-width string and an explorer link has to stay clickable, so nothing is
        cut to 12 characters. Manual verification needs the whole value.
        """
        request = self.db.pro_request(request_id)
        if request is None:
            return ('❓ No such request.', keyboards.ADMIN_MENU, None)
        config = self.db.pro_config()
        snapshot = {'price': request['price_expected'],
                    'currency': request['price_currency'],
                    'duration_days': request['duration_days']}
        days = int(request['duration_days'] or pro_flow.duration_days(config))
        b = Block()
        b.add('💎 <b>PRO REQUEST</b>'+f'  ·  #{request["id"]}')
        b.add(RULE)
        b.add('👤 <b>User</b>')
        b.add(f'🆔 Telegram id: <code>{int(request.get("telegram_user_id") or 0)}</code>')
        username = str(request.get('username') or '')
        b.add(f'👋 Username: {escape("@"+username) if username else "not set"}')
        b.add(f'📦 Current plan: <b>{escape(str(request.get("current_plan") or "NORMAL"))}</b>'
              f'  →  requested: <b>💎 PRO</b>')
        b.add(RULE)
        b.add(f'💰 Price: <b>{escape(pro_flow.price_amount(snapshot) or "not set")} '
              f'{escape(pro_flow.currency(snapshot))}</b>')
        b.add(f'👛 Wallet: <code>{escape(str(request.get("wallet") or config.get("wallet") or "not set"))}</code>')
        b.add(f'🌐 Network: <b>{escape(str(request.get("network") or config.get("network") or "not set"))}</b>')
        b.add(f'⏳ Duration: <b>{days} days</b>')
        b.add(f'📅 Requested: {_when(request["created_at"])}'+
              (f' · submitted {_when(request["submitted_at"])}' if request['submitted_at'] else ''))
        b.add(RULE)
        b.add('📎 <b>Payment proof</b>')
        b.add(f'📸 Screenshot/file: {"attached below" if request.get("screenshot") else "not supplied"}')
        reference = str(request.get('tx_hash') or '').strip()
        if reference:
            kind = 'link' if pro_flow.is_url(reference) else 'hash'
            b.add(f'🔗 Transaction {kind}:')
            b.add(views.proof_line(reference))
        else:
            b.add('🔗 Transaction hash/link: not supplied')
        note = str(request.get('proof_text') or '').strip()
        if note:
            b.add('📝 User text:')
            b.add(f'<code>{escape(note[:600])}</code>')
        b.add(RULE)
        b.add(f'📊 Status: {escape(pro_flow.status_label(request["status"]))}')
        if request['decided_at']:
            b.add(f'🧾 Decided {_when(request["decided_at"])} by '
                  f'<code>{int(request.get("decided_by") or 0)}</code>')
        else:
            b.add('<i>Verify the payment yourself, then approve or reject.</i>')
        return (b.text(), keyboards.admin_pro_request_actions(
            request['id'], decidable=pro_flow.can_decide(request)), request)

    def confirm_request_action(self, action, request_id):
        request = self.db.pro_request(request_id)
        if request is None:
            return ('❓ No such request.', keyboards.ADMIN_MENU)
        if not pro_flow.can_decide(request):
            return (f'ℹ️ Request #{request["id"]} was already '
                    f'{escape(pro_flow.status_label(request["status"]))}.',
                    keyboards.admin_pro_request_actions(request['id'], decidable=False))
        days = int(request['duration_days'] or getattr(self.s, 'bot_pro_default_days', 30))
        b = Block()
        if action == 'capr':
            b.add('⚠️ <b>Confirm PRO activation?</b>')
            b.add(RULE)
            b.add(f'User: {escape(_handle(request))}')
            b.add(f'Duration: {days} days')
            target = 'papr'
        else:
            b.add('⚠️ <b>Reject this request?</b>')
            b.add(RULE)
            b.add(f'User: {escape(_handle(request))}')
            b.add('The user stays on NORMAL and is notified.')
            target = 'prej'
        return (b.text(), keyboards.admin_request_confirm(target, request['id']))

    def decide_pro_request(self, actor, request_id, approve, note=''):
        """Approve/reject once. Returns (text, keyboard, request).

        The persistence layer performs the status transition conditionally, so a
        second tap reports "already decided" instead of granting PRO twice.
        """
        self._require_admin(actor)
        result = self.db.decide_pro_request(request_id, bool(approve), int(actor), note=note)
        if result is None:
            return ('❓ No such request.', keyboards.ADMIN_MENU, None)
        if result.get('already_decided'):
            return (f'ℹ️ Request #{result["id"]} was already '
                    f'{escape(pro_flow.status_label(result["status"]))}. Nothing changed.',
                    keyboards.admin_pro_request_actions(result['id'], decidable=False), result)
        if approve:
            text = (f'✅ <b>PRO activated</b>\n{RULE}\n'
                    f'User: {escape(_handle(result))}\n'
                    f'Duration: {int(result.get("granted_days") or 0)} days\n'
                    f'Approved by: <code>{int(actor)}</code>')
        else:
            text = (f'❌ <b>Request rejected</b>\n{RULE}\n'
                    f'User: {escape(_handle(result))}\n'
                    f'Rejected by: <code>{int(actor)}</code>')
        return (text, keyboards.admin_pro_request_actions(result['id'], decidable=False), result)

    def pro_settings(self):
        config = self.db.pro_config()
        b = Block()
        b.add('⚙️ <b>PRO Settings</b>')
        b.add(RULE)
        b.add(f'💰 Price: {escape(pro_flow.price_text(config))}')
        b.add(f'👛 Wallet: <code>{escape(str(config["wallet"] or "not set"))}</code>')
        b.add(f'🌐 Network: {escape(str(config["network"] or "not set"))}')
        b.add(f'⏳ Duration: {int(config["duration_days"])} days')
        if config.get('note'):
            b.add(f'ℹ️ Note: {escape(str(config["note"])[:160])}')
        b.add(RULE)
        b.add('Update with:')
        b.add('<code>/proconfig price=49 currency=USDT wallet=T... network=TRC20 days=30</code>')
        b.add('<i>Price and wallet are read from here, never hardcoded.</i>')
        return (b.text(), keyboards.admin_pro_requests(0, False, []))

    def set_pro_settings(self, actor, text):
        """`price=49 wallet=T... days=30` -> validated settings write."""
        self._require_admin(actor)
        mapping = {'price': 'price', 'currency': 'currency', 'wallet': 'wallet',
                   'network': 'network', 'days': 'duration_days',
                   'duration': 'duration_days', 'note': 'note'}
        values = {}
        for token in str(text or '').split():
            if '=' not in token:
                continue
            key, raw = token.split('=', 1)
            field = mapping.get(key.strip().lower())
            if field:
                values[field] = raw.strip()
        if not values:
            return self.pro_settings()
        try:
            self.db.set_pro_config(actor=actor, **values)
        except (ValueError, TypeError) as exc:
            return ('⚠️ '+escape(str(exc)), keyboards.admin_pro_requests(0, False, []))
        self.db.bot_log('pro_config_update', telegram_user_id=actor,
                        detail=','.join(sorted(values)))
        text, keyboard = self.pro_settings()
        return ('✅ <b>PRO settings updated</b>\n\n'+text, keyboard)

    # ----------------------------------------------------------- live system
    def live(self):
        health = self.db.bot_system_health()
        b = Block()
        b.add('📡 <b>Live System</b>')
        b.add(RULE)
        b.add(f'Poll interval: {getattr(self.s, "poll_interval", "?")}s · '
              f'Heavy floor: {getattr(self.s, "heavy_min_importance", "?")} · '
              f'Critical floor: {getattr(self.s, "critical_min_importance", "?")}')
        b.add(f'Alert minimum priority: {getattr(self.s, "alert_min_priority", "?")}')
        b.add(f'NORMAL ceiling: importance ≤ {getattr(self.s, "bot_normal_max_importance", "?")} '
              f'and priority ≤ {getattr(self.s, "bot_normal_max_priority", "?")}')
        b.add(f'Critical push to NORMAL: '
              f'{"on" if getattr(self.s, "bot_critical_alerts_for_normal", False) else "off"} · '
              f'Channel gate: {"on" if getattr(self.s, "bot_require_channel", False) else "off"}')
        b.add('')
        b.add(f'Last news fetched: {_when(health["last_news_at"])}')
        b.add(f'Last event updated: {_when(health["last_event_at"])}')
        b.add(f'Last analysis: {_when(health["last_analysis_at"])}')
        b.add(f'Pipeline queue: {escape(str(health["queue"]))[:200]}')
        b.add(f'Delivery queue: pending {health["deliveries_pending"]} · '
              f'dead {health["deliveries_dead"]}')
        if self.router is not None:
            budget = getattr(self.router, 'budget', None)
            if budget is not None:
                b.add(f'AI HTTP attempts this cycle: {getattr(budget, "attempts", "?")}/'
                      f'{getattr(budget, "limit", "?")}')
        b.add('')
        b.add('<i>All values are read live. Nothing on this screen is hardcoded.</i>')
        return (b.text(), keyboards.ADMIN_MENU)

    def models(self):
        b = Block()
        b.add('🤖 <b>AI Models</b>')
        b.add(RULE)
        for label, attr in (('Triage', 'triage_models'), ('Stage', 'stage_models'),
                            ('Stage5', 'stage5_models'), ('Heavy/Final', 'final_models')):
            specs = getattr(self.s, attr, None) or []
            names = ', '.join(getattr(m, 'name', str(m)) for m in specs)
            b.add(f'<b>{label}</b>: {escape(names) or "not configured"}')
        stage0 = getattr(self.s, 'stage0_fact_model', None)
        if stage0 is not None:
            b.add(f'<b>Stage0 facts</b>: {escape(getattr(stage0, "name", str(stage0)))}')
        if self.router is not None and hasattr(self.router, 'status'):
            b.add('')
            b.add('<b>Provider key pools</b> <i>(indexes only, never values)</i>')
            try:
                for provider, keys in (self.router.status() or {}).items():
                    available = sum(1 for k in keys if k.get('available'))
                    b.add(f'• {escape(str(provider))}: {available}/{len(keys)} keys available')
            except Exception:
                b.add('• provider status unavailable right now')
        rows = []
        try:
            rows = self.db.performance_report()
        except Exception:
            rows = []
        if rows:
            b.add('')
            b.add('<b>Measured accuracy</b>')
            for row in rows[:6]:
                b.add(f'• {escape(str(row["stage"]))} {escape(str(row["model"]))}: '
                      f'n={row["total"]} acc={row["accuracy"]:.0%}')
        else:
            b.add('')
            b.add('<i>No evaluated predictions yet: accuracy is unknown, not zero.</i>')
        return (b.text(), keyboards.ADMIN_MENU)

    # ---------------------------------------------------------------- events
    def events(self, page=0):
        page = max(0, int(page or 0))
        from .access_policy import TIERS
        feed = self.db.news_feed(tiers=TIERS, limit=PAGE, offset=page*PAGE, days=14)
        b = Block()
        b.add(f'📰 <b>Events</b> · page {page+1}')
        b.add(RULE)
        if not feed['rows']:
            b.add('No event in the window.')
        for card in feed['rows']:
            b.add(f'#{card["event_id"]} [{card["tier"]}] {escape(str(card["title"] or "")[:70])}')
            b.add(f'    imp {card["importance"]:.1f} · {card["alert_priority"]} · '
                  f'impact {card["price_impact"]} · {_when(card["created_at"])}')
        return (b.text(), keyboards.admin_section_pager('events', page, bool(feed.get('has_next'))))

    def alerts(self, page=0):
        page = max(0, int(page or 0))
        rows = self.db.admin_recent_deliveries(limit=PAGE+1, offset=page*PAGE)
        has_next = len(rows) > PAGE
        rows = rows[:PAGE]
        b = Block()
        b.add(f'🚨 <b>Alerts</b> · page {page+1}')
        b.add(RULE)
        if not rows:
            b.add('No delivery recorded yet.')
        for row in rows:
            b.add(f'#{row["event_id"]} {row["priority"]}/{row["kind"]} → '
                  f'{escape(str(row["user"]))} [{row["status"]}] {_when(row["created_at"])}')
            b.add(f'    {escape(str(row["title"] or "")[:70])}')
        return (b.text(), keyboards.admin_alerts_pager(page, has_next))

    def logs(self, page=0):
        page = max(0, int(page or 0))
        size = PAGE+4
        rows = self.db.recent_bot_logs(limit=size+1, offset=page*size)
        has_next = len(rows) > size
        rows = rows[:size]
        b = Block()
        b.add(f'📋 <b>Logs</b> · page {page+1}')
        b.add(RULE)
        if not rows:
            b.add('Nothing logged yet.')
        for row in rows:
            who = row['telegram_user_id'] or row['user_id'] or '-'
            b.add(f'{_when(row["created_at"])} · {escape(row["action"])} '
                  f'[{escape(row["outcome"])}] u={who}')
            if row['detail']:
                b.add('    '+escape(row['detail'])[:90])
        b.add('')
        b.add('<i>Secrets are redacted at write time.</i>')
        return (b.text(), keyboards.admin_section_pager('logs', page, has_next))

    def analytics(self):
        data = self.db.bot_analytics(days=int(getattr(self.s, 'bot_intel_window_days', 7)))
        b = Block()
        b.add(f'📊 <b>Analytics</b> · last {data["days"]}d')
        b.add(RULE)
        b.add(f'Users: {data["users_total"]} · PRO: {data["users_pro"]} · '
              f'new: {data["new_users"]} · active: {data["active_users"]}')
        b.add('')
        b.add('<b>Events by access tier</b>')
        for tier, count in (data['by_tier'] or {}).items():
            b.add(f'• {escape(str(tier))}: {count}')
        b.add('')
        b.add('<b>Events by alert priority</b>')
        for priority, count in (data['by_priority'] or {}).items():
            b.add(f'• {escape(str(priority))}: {count}')
        b.add('')
        b.add('<b>Top event classes</b>')
        for kind, count in (data['by_type'] or {}).items():
            b.add(f'• {escape(str(kind))}: {count}')
        if data['deliveries_by_kind']:
            b.add('')
            b.add('<b>Deliveries by kind</b>')
            for kind, count in data['deliveries_by_kind'].items():
                b.add(f'• {escape(str(kind))}: {count}')
        return (b.text(), keyboards.ADMIN_MENU)

    # --------------------------------------------------------------- actions
    def act(self, actor_telegram_id, action, target_id, days=None):
        """Every mutation is logged with the acting admin id."""
        self._require_admin(actor_telegram_id)
        default_days = int(getattr(self.s, 'bot_pro_default_days', 30))
        days = int(days or default_days)
        if action == 'pro_on':
            user = self.db.set_plan(target_id, PLAN_PRO, days=days, actor=actor_telegram_id,
                                   reference='admin-grant')
            return f'✅ #{target_id} is now 💎 PRO for {days} day(s).' if user else '❓ No such user.'
        if action == 'pro_off':
            user = self.db.set_plan(target_id, 'NORMAL', actor=actor_telegram_id)
            return f'✅ #{target_id} is back to 👤 NORMAL.' if user else '❓ No such user.'
        if action == 'extend':
            user = self.db.extend_pro(target_id, days, actor=actor_telegram_id)
            return (f'✅ #{target_id} extended by {days} day(s) '
                    f'(until {_when(user["expires_at"])}).') if user else '❓ No such user.'
        if action == 'expire':
            user = self.db.expire_pro(target_id, actor=actor_telegram_id)
            return f'✅ #{target_id} PRO expired.' if user else '❓ No such user.'
        if action == 'ban':
            user = self.db.set_banned(target_id, True, actor=actor_telegram_id)
            return f'🚫 #{target_id} banned.' if user else '❓ No such user.'
        if action == 'unban':
            user = self.db.set_banned(target_id, False, actor=actor_telegram_id)
            return f'✅ #{target_id} unbanned.' if user else '❓ No such user.'
        return '❓ Unknown admin action.'
