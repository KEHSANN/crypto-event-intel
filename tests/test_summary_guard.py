import unittest
from test_regressions import impact, ARTICLES
from app.pipeline.impact_policy import apply_policy, source_coverage

class SummaryGuardTests(unittest.TestCase):
    def test_last_command_summary_also_withholds_percent_forecast(self):
        data=impact(); data['verdict_summary']='Expect -12% in six hours.'
        out=apply_policy(data,'one:model',{},ARTICLES,source_coverage(ARTICLES))
        self.assertNotIn('-12%',out['verdict_summary'])
        self.assertIn('-12%',out['raw_model_output']['verdict_summary'])

if __name__ == '__main__': unittest.main()
