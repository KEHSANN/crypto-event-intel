"""READ-ONLY SQLite audit for possible historical duplicate incidents.

Usage: python audit_events.py --database /absolute/path/to/crypto_intel.db
Never merges events or changes a job. Uses sqlite mode=ro and query_only.
Reports candidate PAIRS, not independently verified duplicates. Candidate window
is bounded. Older or ambiguous records can need manual incident review.
"""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from app.pipeline.event_identity import select_match, event_facts


def read_json(value, default):
    try:
        return json.loads(value) if value else default
    except (ValueError, TypeError):
        return default


def audit(path, days=7, limit=500, window_hours=24, threshold=.85):
    file = Path(path).resolve(strict=True)
    con = sqlite3.connect(file.as_uri()+'?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA query_only=ON')
        since = (datetime.utcnow()-timedelta(days=days)).isoformat(sep=' ')
        total = con.execute('SELECT count(*) FROM events WHERE updated_at >= ?', (since,)).fetchone()[0]
        rows = con.execute('SELECT * FROM events WHERE updated_at >= ? ORDER BY id DESC LIMIT ?',
                           (since, limit)).fetchall()
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        models = dict(con.execute('SELECT event_id, model_key FROM event_vector_models')) if 'event_vector_models' in tables else {}
        events = []
        for row in rows:
            d = dict(row)
            for k, default in [('state', {}), ('assets', []), ('key_claims', []), ('embedding', None)]:
                d[k] = read_json(d.get(k), default)
            first = con.execute('SELECT min(coalesce(published_at,fetched_at)) FROM news_items WHERE event_id=?', (d['id'],)).fetchone()[0]
            d['_first_published_at'] = first or d.get('created_at')
            d['_embedding_model_key'] = models.get(d['id'])
            events.append(SimpleNamespace(**d))
        pairs = []
        for index, e in enumerate(events):
            for old in events[index+1:]:
                match, similarity, reason = select_match(event_facts(e), [old], e.embedding or [],
                    e._embedding_model_key, e._first_published_at, window_hours, threshold)
                if match:
                    pairs.append({'event_ids': [old.id, e.id], 'titles': [old.title, e.title],
                                  'similarity': round(similarity, 4), 'reason': reason})
        review_jobs = []
        if 'batch_jobs' in tables:
            review_jobs = [dict(r) for r in con.execute("SELECT id, news_id, status, last_error FROM batch_jobs WHERE last_error LIKE 'identity_review_required:%' ORDER BY id DESC LIMIT 100")]
        return {'read_only': True, 'candidate_window_days': days, 'events_scanned': len(events),
                'events_in_window': total, 'candidate_limit_reached': total > limit,
                'possible_duplicate_pairs': pairs, 'identity_review_jobs_latest_100': review_jobs,
                'warning': 'Heuristic candidates only. No merges or other writes were performed.'}
    finally:
        con.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--days', type=int, default=7)
    parser.add_argument('--limit', type=int, default=500)
    parser.add_argument('--window-hours', type=int, default=24)
    parser.add_argument('--threshold', type=float, default=.85)
    args = parser.parse_args()
    if args.days <= 0 or not 1 <= args.limit <= 2000 or args.window_hours <= 0 or not 0 <= args.threshold <= 1:
        parser.error('invalid audit limits')
    print(json.dumps(audit(args.database, args.days, args.limit, args.window_hours, args.threshold),
                     ensure_ascii=False, indent=2))
