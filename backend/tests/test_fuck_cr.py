"""FUCK_CR mode boundary and syntax shadow; no live railway/model calls."""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError
from app.config import Settings
from app.fuck_cr import Mode, selected_mode
from app.fuck_cr.shadow import candidates
from app import metrics
from app.pipeline import service_dispatch


class FuckCR(unittest.TestCase):
    def settings(self, mode='legacy'):
        return Settings(_env_file=None, fuck_cr_mode=mode)

    def test_default_and_environment_switch(self):
        with patch.dict(os.environ, {'FUCK_CR_MODE':'shadow'}):
            self.assertEqual(Settings(_env_file=None).fuck_cr_mode,'shadow')
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Settings(_env_file=None).fuck_cr_mode,'phase1')

    def test_phase1_admits_passenger_codes_only(self):
        with patch.dict(os.environ, APP_VARIANT="main"), patch("app.config.get_settings", return_value=self.settings("phase1")):
            self.assertEqual(service_dispatch.train_codes("V25、N3、Z3、Y701、X1、DH1、0V25"), ["V25", "N3", "Z3", "Y701"])

    def test_v2_syntax_and_passenger_admission_are_separate(self):
        from app.rail_code import parse
        from app.tools._rt12306 import passenger_code_supported
        for code, domain in [('X1', 'passenger_candidate'), ('DH1', 'freight_candidate'),
                             ('DJ101', 'work_candidate'), ('0V25', 'unknown'), ('71001', 'freight_candidate')]:
            self.assertEqual(parse(code)[0]['domain'], domain)
            self.assertEqual(passenger_code_supported(code), domain == 'passenger_candidate')

    def test_snapshot_keeps_direction_and_excludes_unchanged_numbers(self):
        from app.fuck_cr.phase1 import ALIASES, REUSED_CODES, candidates
        with patch.dict(os.environ, APP_VARIANT="main"), patch("app.config.get_settings", return_value=self.settings("phase1")):
            from app.fuck_cr.phase1 import _snapshot
            expected = {(old, new, origin, destination) for old, origin, destination, new in _snapshot['rows'] if old != new}
            self.assertEqual({(r.old, r.new, r.origin, r.destination) for r in ALIASES}, expected)
            self.assertEqual(len(ALIASES), len(expected))
            self.assertIn("Z61", REUSED_CODES)
            reverse, = candidates("K286", "2026-11-26")
            self.assertEqual((reverse.new, reverse.origin, reverse.destination), ("V26", "烟台", "北京"))
            self.assertFalse(candidates("K286", "2026-11-24"))
            self.assertFalse(candidates("K286", "invalid date"))

    def test_reused_number_needs_route_and_provider_error_is_not_no_match(self):
        from app.fuck_cr.phase1 import resolve
        from app.tools import _rt12306 as rt
        search = AsyncMock(side_effect=rt.Realtime12306Error("upstream unavailable"))
        with patch.dict(os.environ, APP_VARIANT="main"), patch("app.config.get_settings", return_value=self.settings("phase1")), patch.object(rt, "search_train_identity", search):
            self.assertIsNone(asyncio.run(resolve("train.schedule", {"train": "Z61", "date": "2026-11-26"})))
            search.assert_not_awaited()
            with self.assertRaises(rt.Realtime12306Error):
                asyncio.run(resolve("train.schedule", {"train": "K286", "date": "2026-11-26"}))
            search.assert_awaited_once_with("K286", "2026-11-26", strict=True)

    def test_cross_midnight_seat_row_requires_service_origin_day(self):
        from app.fuck_cr.phase1 import ALIASES, match_sale_row
        alias = next(item for item in ALIASES if item.old == "1461")
        def row(code, service_day, origin="BJP", internal_id="internal"):
            return "|".join(["", "", internal_id, code, origin, "SHH", "BBH", "SHH",
                             "00:51", "06:45", "05:54", "", "", service_day])
        def match(*rows):
            return match_sale_row(rows, old="1461", origin="BBH", destination="SHH",
                                  aliases_by_route={("V6061", "BJP", "SHH"): alias}, boarding_day="2026-11-26")
        self.assertIsNone(match(row("V6061", "20261124")))
        self.assertIsNone(match(row("V6061", "")))
        self.assertIsNone(match(row("V6061", "20261127")))
        self.assertIsNone(match(row("V6061", "20261125", origin="BXP")))
        self.assertIsNone(match(row("1461", "20261124"), row("V6061", "20261125")))
        self.assertIsNone(match(row("V6061", "20261125"), row("V6061", "20261125", internal_id="other")))
        self.assertEqual(match(row("V6061", "20261125")), alias)

    def test_reserved_new_mode_and_typos_fail_explicitly(self):
        for mode in ['reform_2026','2026','automatic','SHADOW','']:
            with self.assertRaises(ValidationError):self.settings(mode)
        with self.assertRaisesRegex(ValidationError,'not ready'):
            self.settings('reform_2026')

    def test_lm_keeps_legacy(self):
        with patch.dict(os.environ,APP_VARIANT='lm'):
            self.assertIs(selected_mode(self.settings('shadow')),Mode.LEGACY)

    def test_intact_candidates_do_not_claim_passenger_admission(self):
        known,unknown=candidates('G1 X1 V6001 DH1 DJ55001 71001次 AB123次 12306次',['G1'])
        self.assertEqual(known,['G1','X1','V6001','DH1','DJ55001','71001'])
        self.assertEqual(unknown,['AB123'])
        self.assertNotIn('123',known)
        self.assertNotIn('12306',known)

    def test_shadow_cannot_change_codes_or_selected_service(self):
        texts=['G1明天时刻表','X1明天时刻表','V6001次余票','DH1次票价',
               'G1、G2明天北京南到上海虹桥票价','CR400AF今天交路','2026年10月18日G1时刻表']
        with patch.dict(os.environ,APP_VARIANT='main'):
            with patch('app.config.get_settings',return_value=self.settings('legacy')):
                baseline=[(service_dispatch.train_codes(t),service_dispatch.decide(t)) for t in texts]
            with patch('app.config.get_settings',return_value=self.settings('shadow')):
                preview=[(service_dispatch.train_codes(t),service_dispatch.decide(t)) for t in texts]
            self.assertEqual(baseline,preview)

    def test_metrics_are_counts_not_inputs_and_legacy_is_silent(self):
        with metrics._LOCK:metrics._RULE_COMPARISONS.clear()
        with patch.dict(os.environ,APP_VARIANT='main'):
            with patch('app.config.get_settings',return_value=self.settings('legacy')):
                service_dispatch.train_codes('G1 X1 secret-private-input')
            self.assertEqual(metrics.snapshot()['rule_comparisons'],{})
            with patch('app.config.get_settings',return_value=self.settings('shadow')):
                service_dispatch.train_codes('G1')
                service_dispatch.train_codes('X1 secret-private-input')
                service_dispatch.train_codes('CR400A车型')
            counters=metrics.snapshot()['rule_comparisons']
            self.assertEqual(counters,{'fuck_cr.syntax':{'calls':3,'same':2,'different':1}})
            serialized=json.dumps(counters)
            for secret in ['G1','X1','secret-private-input','CR400A']:
                self.assertNotIn(secret,serialized)

    def test_settings_mode_partitions_existing_configuration_scope(self):
        from app.query_cache import query_scope
        with patch('app.config.get_settings',return_value=self.settings('legacy')):
            before=query_scope()
        with patch('app.config.get_settings',return_value=self.settings('shadow')):
            after=query_scope()
        self.assertNotEqual(before,after)


if __name__=='__main__':unittest.main()
