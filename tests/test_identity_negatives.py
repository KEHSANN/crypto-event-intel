import unittest
from test_regressions import facts
from app.pipeline.event_identity import compatible, strong_identity

class MoreIdentityTests(unittest.TestCase):
    def test_shared_btc_in_narrative_not_identity(self):
        a = facts(entity='ChainA',target='ProtocolA',state={},summary='BTC unaffected by exploit.',key_claims=[])
        b = facts(entity='ChainB',target='ProtocolB',state={},summary='BTC unaffected by exploit.',key_claims=[])
        self.assertFalse(compatible(a,b))

    def test_zero_recovery_not_strong_anchor(self):
        f = facts(state={'affected_protocol':'Tectonic','recovered_usd':0})
        self.assertFalse(strong_identity(f,f))

    def test_positive_rounded_recovery_matches_same_role(self):
        a = facts(state={'affected_protocol':'Tectonic','recovered_usd':111000000})
        b = facts(state={'affected_protocol':'Tectonic','recovered_usd':111200000})
        self.assertTrue(strong_identity(a,b))

if __name__ == '__main__': unittest.main()
