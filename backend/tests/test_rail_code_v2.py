"""Offline identity, historical-date and fallback contract tests."""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

from app.rail_code import parse, is_train_code, routing_supported
from app.rail_code.lookup import AliasIndex, INDEX, lookup, status
from app.rail_code.taxonomy import RULES


class RailCode(unittest.IsolatedAsyncioTestCase):
    def test_complete_tokens_and_historical_metadata(self):
        codes = 'X1 G1 T109 K285 V6001 N3 DH1 DJ101 71001'
        self.assertEqual([r['code'] for r in parse(codes + '次')], codes.split())
        self.assertEqual(parse('AB123次'), [])
        self.assertEqual(parse('fooX1 V6001abc'), [])
        self.assertFalse(is_train_code('X1次'))
        self.assertTrue(is_train_code('X1'))
        self.assertFalse(routing_supported('DH1'))
        self.assertFalse(routing_supported('K285', '2026-12-06'))
        self.assertEqual(parse('K285', '2026-12-06')[0]['regime'], 'legacy')
        self.assertEqual(parse('1461')[0]['domain'], 'passenger_candidate')
        self.assertFalse(routing_supported('T109', '2026-11-24'))
        with patch.dict(RULES, phase2_date='2027-01-01'):
            self.assertFalse(routing_supported('T109', '2026-12-31'))
            self.assertTrue(routing_supported('T109', '2027-01-01'))
        self.assertEqual(parse('L1234', '2020-01-01')[0]['domain'], 'passenger_candidate')
        self.assertEqual(parse('L1234', '2020-01-01')[0]['tier'], 'conventional_v')
        self.assertFalse(routing_supported('X1', '2020-01-01'))
        for invalid_date in ('2026-02-30', '2026-W01-1'):
            with self.assertRaises(ValueError):
                parse('G1', invalid_date)

    async def test_snapshot_all_rows_reverse_lookup(self):
        self.assertEqual(len(INDEX.rows), 1640)
        self.assertEqual(status()['alias_count'], 1522)
        self.assertEqual(status()['unchanged_count'], 118)
        for row in INDEX.rows:
            for code in (row['old_code'], row['new_code']):
                result = await lookup(code, '2026-12-06')
                self.assertTrue(any(all(item[k] == row[k] for k in ('old_code','new_code','origin','destination'))
                                    for item in result['exact_matches']), row)

    async def test_reused_code_and_not_effective_yet(self):
        result = await lookup('Z61', '2026-12-06')
        self.assertTrue(result['ambiguous'])
        self.assertEqual({(r['old_code'],r['new_code']) for r in result['exact_matches']}, {('Z61','Z49'),('Z161','Z61')})
        result = await lookup('K285', '2026-11-24')
        self.assertFalse(result['exact_matches'][0]['effective'])
        self.assertEqual(result['parsed']['regime'], 'legacy')
        result = await lookup('北京', '2026-12-06')
        self.assertTrue(result['related_matches'])
        self.assertIsNone(result['parsed'])

    async def test_external_failure_and_cancellation(self):
        class Broken:
            async def lookup(self, q, day):
                raise RuntimeError('upstream private error')
        result = await lookup('G99999', provider=Broken())
        self.assertEqual(result['exact_matches'], [])
        class Cancelled:
            async def lookup(self, q, day):
                raise asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await lookup('G99999', provider=Cancelled())

    async def test_external_multiple_tokens_cannot_enter_cache(self):
        from app.rail_code.lookup import HttpLookupProvider
        from unittest.mock import AsyncMock
        rows = [{'old_code':'K1','new_code':'G1 G2','origin':'A','destination':'B','effective_date':'2026-11-25'}]
        with patch('app.tools._http.get_text_ex', AsyncMock(return_value=(json.dumps({'exact_matches':rows}),False))):
            with self.assertRaises(ValueError):
                await HttpLookupProvider('https://example.org/lookup').lookup('K1','2026-12-06')

    def test_incremental_phase_keeps_dates_and_reused_identities(self):
        payload = {'effective_origin_date':'2026-11-25', 'rows':[['K1','A','B','V1']],
                   'phases':[{'name':'phase2', 'effective_origin_date':'2027-01-01',
                              'rows':[['D1','C','D','K1']]}]}
        index = AliasIndex(json.dumps(payload).encode())
        result = index.lookup('K1', '2026-12-06')
        self.assertEqual([r['effective'] for r in result], [True,False])
        self.assertTrue(all(r['reused_warning'] for r in result))

    def test_rule_reload_is_atomic_and_rejects_bad_update(self):
        from app.rail_code import taxonomy
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'rules.json'
            updated = {**taxonomy.RULES, 'phase2_date':'2027-01-01'}
            path.write_text(json.dumps(updated))
            with patch.object(taxonomy, 'RULE_FILE', path), patch.object(taxonomy, '_RULE_STAMP', -1), patch.object(taxonomy, 'RULES', dict(taxonomy.RULES)):
                self.assertTrue(routing_supported('T109','2027-01-01'))
                path.write_text('{broken')
                self.assertTrue(routing_supported('T109','2027-01-01'))

    def test_invalid_snapshot_rejected(self):
        for rows in [[['K1']], [['K1','A','B','V1']]*2, [['K1','A','B','G1 G2']]]:
            with self.assertRaises(ValueError):
                AliasIndex(json.dumps({'effective_origin_date':'2026-11-25','rows':rows}).encode())

    def test_live_12306_bundle_discovery_and_extraction(self):
        from app.rail_code.live_12306 import discover_bundle_url, extract_rows_from_bundle

        html = '<html><head><script src="js/common.111.js"></script><script src="js/trainPrefix.a3e390a.js"></script></head></html>'
        url, asset = discover_bundle_url(html)
        self.assertEqual(asset, 'trainPrefix.a3e390a.js')
        self.assertTrue(url.endswith('/trainPrefix/js/trainPrefix.a3e390a.js'))

        sample_rows = [[f'K{i}', '北京', '上海', f'V{i}'] for i in range(1, 105)]
        js_bundle = f'function(e){{e.exports={json.dumps(sample_rows, ensure_ascii=False)}}}'.encode('utf-8')
        extracted = extract_rows_from_bundle(js_bundle)
        self.assertEqual(len(extracted), 104)
        self.assertIn(['K1', '北京', '上海', 'V1'], extracted)

    async def test_live_mode_uses_provider_and_bypasses_local(self):
        class LiveStub:
            async def lookup(self, q, day):
                return [{
                    'old_code': 'K246', 'new_code': 'V246',
                    'origin': '成都龙泉驿', 'destination': '扬州',
                    'effective_date': '2026-11-25', 'phase': 'phase1',
                    'source': 'live_stub', 'direction': 'old_to_new',
                    'effective': True, 'reused_warning': False,
                    'old_tier': 'conventional_k', 'new_tier': 'conventional_v', 'new_tier_label': '普通旅客列车',
                }]
        res = await lookup('K246', '2026-12-06', provider=LiveStub(), live=True)
        self.assertTrue(res['live'])
        self.assertEqual(res['exact_matches'][0]['origin'], '成都龙泉驿')


if __name__ == '__main__':
    unittest.main()
