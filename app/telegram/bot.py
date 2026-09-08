import logging
from html import escape, unescape
import re
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler
log = logging.getLogger(__name__)

class TelegramBot:
    def __init__(self,settings,db,router):
        self.s,self.db,self.router = settings,db,router
        self.app = Application.builder().token(settings.telegram_bot_token).build()
        self.app.add_handler(CommandHandler('start',self.cmd_start))
        for name,method in [('status',self.cmd_status),('stats',self.cmd_stats),('performance',self.cmd_performance),
                            ('last',self.cmd_last),('keys',self.cmd_keys)]:
            async def restricted(update,context,handler=method):
                if not self.s.telegram_alert_chat_id or str(update.effective_chat.id) != str(self.s.telegram_alert_chat_id):
                    await update.effective_message.reply_text('This command is restricted to the configured alert chat.')
                    return
                await handler(update,context)
            self.app.add_handler(CommandHandler(name,restricted))

    async def start(self):
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling(drop_pending_updates=True)

    async def stop(self):
        try:
            await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()
        except Exception:
            pass

    async def send_alert(self,text):
        if not self.s.telegram_alert_chat_id:
            return False
        # ONE Telegram message per outbox entry. Avoid partial multi-message sends.
        # Long HTML becomes a shorter plain message instead of slicing unbalanced tags.
        mode = ParseMode.HTML
        if len(text.encode('utf-16-le'))//2 > 3900:
            text = unescape(re.sub(r'<[^>]*>','',text))
            while len(text.encode('utf-16-le'))//2 > 3750:
                text = text[:-100]
            text += '\n[Shortened alert. Full analysis is retained in the database.]'
            mode = None
        try:
            await self.app.bot.send_message(chat_id=self.s.telegram_alert_chat_id,text=text,
                                           parse_mode=mode,disable_web_page_preview=True)
            return True
        except Exception as exc:
            log.warning('Telegram delivery unconfirmed: %s',type(exc).__name__)
            return False

    async def cmd_start(self,update,context):
        await update.effective_message.reply_text('Crypto Event Intel: batch-first processing every '
            f'{self.s.poll_interval} seconds.\n/status /stats /performance /last /keys\n'
            f'Your chat id: {update.effective_chat.id}')

    async def cmd_status(self,update,context):
        lines = [f'Poll: {self.s.poll_interval}s; triage batch <= {self.s.triage_batch_size}; '
            f'Heavy threshold: {self.s.heavy_min_importance}',
            f'AI HTTP attempts this cycle: {self.router.budget.attempts}/{self.router.budget.limit}',
            'Triage sequential fallback: '+', '.join(m.name for m in self.s.triage_models),
            'Heavy sequential fallback: '+', '.join(m.name for m in self.s.final_models)]
        await update.effective_message.reply_text('\n'.join(lines)[:3900])

    async def cmd_stats(self,update,context):
        await update.effective_message.reply_text('Pipeline totals:\n'+str(self.db.stats())+
                                                '\nDurable queue:\n'+str(self.db.batch_stats()))

    async def cmd_keys(self,update,context):
        lines = []
        for name,keys in self.router.status().items():
            lines.append(name)
            for key in keys:
                lines.append(f"  #{key['index']}: available={key['available']} cooldown={key['cooldown_s']}s")
        await update.effective_message.reply_text('\n'.join(lines)[:3900] or 'No providers')

    async def cmd_performance(self,update,context):
        rows = self.db.performance_report()
        text = '\n'.join(f"{r['stage']} {r['model']}: n={r['total']} accuracy={r['accuracy']:.1%}" for r in rows)
        await update.effective_message.reply_text(text[:3900] or 'No evaluated predictions yet.')

    async def cmd_last(self,update,context):
        lines = []
        for row in self.db.recent_analyses(5):
            result = row.final or row.stage5 or row.stage4 or {}
            lines.append(f"#{row.id} event {row.event_id} [{row.final_layer}] "+str(result.get('verdict_summary',''))[:500])
        await update.effective_message.reply_text('\n'.join(lines)[:3900] or 'No delivered alerts yet.')
