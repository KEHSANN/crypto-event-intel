import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from test_regressions import facts, event, NOW
from app.pipeline.stage0_dedup import Stage0, IdentityReviewRequired
from audit_events import audit


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_ambiguity_defers_job_without_creating_third_event(self):
        class DB:
            error = None
            def get_news(self, ident): return NS(published_at=NOW, fetched_at=NOW)
            def defer_job(self, ident, error, settings): self.error = error
            def assign_batch_event(self, *a, **kw): raise AssertionError('Must not create a third event')
        db = DB()
        s = Stage0(NS(event_identity_window_hours=24, similarity_threshold=.85), db, None)
        j = NS(id=1, news_id=1, assignment=None, embedding_cache={'model':'embed:3'})
        with self.assertRaises(IdentityReviewRequired):
            await s.run_prepared(j, facts(), [1,0,0], [event(ident=66),event(ident=72)])
        self.assertTrue(db.error.startswith('identity_review_required:'))

    async def test_read_only_audit_reports_pair_without_modifying_database(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'sample.db'
            c = sqlite3.connect(p)
            c.executescript('''
            CREATE TABLE events (id INTEGER, title TEXT, event_type TEXT, entity TEXT,
                action TEXT, target TEXT, assets TEXT, state TEXT, key_claims TEXT,
                embedding TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE news_items (event_id INTEGER, published_at TEXT, fetched_at TEXT);
            CREATE TABLE event_vector_models (event_id INTEGER, model_key TEXT);
            ''')
            f = facts()
            for ident in (66,72):
                c.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                    (ident, f['summary'],f['event_type'],f['entity'],f['action'],f['target'],
                    json.dumps(f['assets']),json.dumps(f['state']),json.dumps(f['key_claims']),
                    '[1,0,0]',str(NOW),str(NOW)))
                c.execute('INSERT INTO news_items VALUES (?,?,?)',(ident,str(NOW),str(NOW)))
                c.execute('INSERT INTO event_vector_models VALUES (?,?)',(ident,'embed:3'))
            c.commit(); c.close()
            before = hashlib.sha256(p.read_bytes()).hexdigest()
            report = audit(p)
            self.assertEqual(report['possible_duplicate_pairs'][0]['event_ids'],[66,72])
            self.assertTrue(report['read_only'])
            self.assertEqual(before,hashlib.sha256(p.read_bytes()).hexdigest())


if __name__ == '__main__': unittest.main()
