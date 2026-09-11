"""Sequential fallback is one analyst, not a multi-model consensus."""
import json
import logging
from .impact_policy import HEAVY_SYSTEM, validate_impact, apply_policy

log = logging.getLogger(__name__)


class HeavyAnalysis:
    def __init__(self, settings, router):
        self.s, self.router = settings, router

    @staticmethod
    def build_context(article, event_dump, history, related, market_ctx, stage2):
        # Legacy call signature retained. Historical outcomes are not a calibrated
        # event-study sample, so they cannot serve as quantitative validation.
        return json.dumps({'articles': json.loads(article), 'event': event_dump,
                           'update_history': history, 'market_snapshot': json.loads(market_ctx),
                           'importance': stage2,
                           'calibration': 'NO_VALIDATED_RETURN_ESTIMATOR'},
                          ensure_ascii=False, default=str)

    async def run(self, context, event=None, articles=None, coverage=None):
        event, articles, coverage = event or {}, articles or [], coverage or {}
        results = []
        for spec in self.s.final_models:
            if not self.router.has(spec.provider):
                continue
            # Use the richer nullable-range contract, not legacy forced-number validation.
            result = await self.router.ask_json(spec, HEAVY_SYSTEM, context,
                                               temperature=0.0, max_tokens=4000)
            if result.ok:
                try:
                    validate_impact(result.data)
                except (ValueError, TypeError, OverflowError) as exc:
                    result.ok, result.error = False, 'invalid qualitative impact schema: '+str(exc)[:120]
            results.append(result)
            if result.ok:
                output = apply_policy(result.data, spec.name, event, articles, coverage)
                output['models_failed'] = [r.spec.name for r in results if not r.ok]
                log.info('Heavy winner=%s; analyst_count=1; quantitative_forecast=withheld', spec.name)
                return output, results
        return {'assets': {}, 'fallback_exhausted': True, 'models_ok': [],
                'models_failed': [r.spec.name for r in results], 'winner': None,
                'is_critical': False, 'responding': 0}, results
