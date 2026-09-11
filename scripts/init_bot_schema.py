"""Create the new bot_* tables and seed plan limits.

Additive and idempotent: `create_all` only issues CREATE TABLE for tables that do
not exist yet, so no existing table, column or row is touched. Running the app
normally performs the same work (Database.__init__ calls create_all), this script
just lets you do it, and verify it, before starting the bot.

    python scripts/init_bot_schema.py            # create + seed
    python scripts/init_bot_schema.py --check    # report only, no writes
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import inspect                                   # noqa: E402

from app.config import Settings                                  # noqa: E402
from app.db.models import Base                                   # noqa: E402
from app.db.repository import Database                            # noqa: E402
from app.telegram import models as bot_models                     # noqa: E402
from app.telegram.config import BotConfig                          # noqa: E402
from app.telegram.repo import BotRepository                        # noqa: E402

BOT_TABLES = tuple(sorted(name for name in Base.metadata.tables
                          if name.startswith('bot_')))


def main():
    parser = argparse.ArgumentParser(description='Initialise NeuroPulse bot tables')
    parser.add_argument('--check', action='store_true', help='report only, never write')
    parser.add_argument('--database', default='', help='override DB_URL')
    args = parser.parse_args()

    settings = Settings.load()
    url = args.database or settings.db_url
    print('database:', url)
    print('bot tables declared:', ', '.join(BOT_TABLES))

    if args.check:
        from sqlalchemy import create_engine
        engine = create_engine(url, future=True)
        existing = set(inspect(engine).get_table_names())
        for name in BOT_TABLES:
            print(('  present  ' if name in existing else '  MISSING  ') + name)
        missing = [n for n in BOT_TABLES if n not in existing]
        print('result:', 'up to date' if not missing else f'{len(missing)} table(s) missing')
        return 0

    db = Database(url)                    # create_all runs here
    existing = set(inspect(db.engine).get_table_names())
    for name in BOT_TABLES:
        print(('  ok       ' if name in existing else '  FAILED   ') + name)
    config = BotConfig.load(settings)
    repo = BotRepository(db)
    repo.seed_plans(list(config.plans.values()))
    print('plans seeded:', ', '.join(sorted(repo.plan_overrides())))
    for warning in config.warnings():
        print('warning:', warning)
    print('done. No existing table was altered.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
