import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from ..config import Settings
from ..db.repository import Database
from ..providers.router import LLMRouter

log = logging.getLogger(__name__)


class TelegramBot:
    def __init__(self, settings: Settings, db: Database, router: LLMRouter):
        self.s, self.db, self.router = settings, db, router
        self.app: Application = Application.builder().token(settings.telegram_bot_token).build()
        for cmd, fn in (("start", self.cmd_start), ("status", self.cmd_status), ("stats", self.cmd_stats),
                        ("performance", self.cmd_performance), ("last", self.cmd_last), ("keys", self.cmd_keys)):
            self.app.add_handler(CommandHandler(cmd, fn))

    # ---------------- lifecycle
    async def start(self) -> None:
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling(drop_pending_updates=True)
        log.info("Telegram bot started")

    async def stop(self) -> None:
        try:
            await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()
        except Exception:  # noqa: BLE001
            pass

    async def send_alert(self, text: str) -> None:
        if not self.s.telegram_alert_chat_id:
            log.warning("TELEGRAM_ALERT_CHAT_ID not set; alert:\n%s", text)
            return
        try:
            await self.app.bot.send_message(chat_id=self.s.telegram_alert_chat_id, text=text[:4000],
                                            parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        except Exception as e:  # noqa: BLE001
            log.error("send_alert failed: %s", e)

    # ---------------- commands
    async def cmd_start(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(
            "🧠 Crypto Event Intelligence\n\n/status – providers & key pools\n/stats – pipeline funnel\n"
            "/performance – model accuracy\n/last – latest alerts\n/keys – key health\n\n"
            f"Your chat id: {update.effective_chat.id}")

    async def cmd_status(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        lines = ["<b>Providers</b>"]
        for name, keys in self.router.status().items():
            ok = sum(1 for k in keys if k["available"])
            lines.append(f"• {name}: {ok}/{len(keys)} keys available")
        lines += ["", "<b>Stage models</b>"] + [f"• {m.name}" for m in self.s.stage_models]
        lines += ["", "<b>Final models</b>"] + [f"• {m.name}" for m in self.s.final_models]
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def cmd_keys(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        lines = []
        for name, keys in self.router.status().items():
            lines.append(f"<b>{name}</b>")
            for k in keys:
                st = "✅" if k["available"] else f"⛔ ({k['cooldown_s']}s)"
                lines.append(f"  #{k['index']} {k['key']} {st} ok={k['ok']} fail={k['fail']}"
                             + (f"\n     last: {k['last_error'][:80]}" if k["last_error"] and not k["available"] else ""))
        await update.message.reply_text("\n".join(lines) or "no providers", parse_mode=ParseMode.HTML)

    async def cmd_stats(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        s = self.db.stats()
        text = (f"<b>Funnel</b>\nNews ingested: {s['news']}\n  duplicates: {s['duplicates']}\n"
                f"  updates: {s['updates']}\nEvents: {s['events']}\nAnalyses (passed stage 4): {s['analyses']}\n"
                f"  critical: {s['critical']}\n  alerted: {s['alerts']}\nPredictions: {s['predictions']}\n"
                f"Evaluated outcomes: {s['outcomes']}")
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)

    async def cmd_performance(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        rows = sorted(self.db.performance_report(), key=lambda r: (r["stage"], -r["accuracy"]))
        if not rows:
            await update.message.reply_text("No evaluated predictions yet.")
            return
        lines = ["<b>Model performance (direction accuracy)</b>"]
        for r in rows:
            lines.append(f"• {r['stage']} | {r['model']} | n={r['total']} | acc={r['accuracy'] * 100:.0f}% "
                         f"| score={r['avg_score']:.2f}")
        await update.message.reply_text("\n".join(lines)[:4000], parse_mode=ParseMode.HTML)

    async def cmd_last(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        rows = self.db.recent_analyses(5)
        if not rows:
            await update.message.reply_text("No alerts yet.")
            return
        lines = []
        for a in rows:
            layer_data = a.final or a.stage5 or a.stage4 or {}
            assets = layer_data.get("assets", {})
            summ = ", ".join(f"{t}:{v['direction']}/{v['magnitude']}" for t, v in assets.items())
            lines.append(f"#{a.id} event {a.event_id} [{a.final_layer}] {summ}")
        await update.message.reply_text("\n".join(lines))
