"""Offline public tool contract and preserved business boundaries."""
from __future__ import annotations
import asyncio
from datetime import timedelta
import unittest
from unittest.mock import AsyncMock, patch

from app.agent_v2 import actions, tools
from app.tools.base import ToolResult
from app.dates import railway_today


class Contracts(unittest.TestCase):
    def test_nine_schemas_and_strict_validation(self):
        names = [item['function']['name'] for item in tools.schemas()]
        self.assertTrue(set(tools._SPECS).issubset(names))
        self.assertEqual(len(names), len(set(names)))
        for name, args in [('station_lookup', {'name': '北京', 'extra': True}),
                           ('station_lookup', {'name': '北京', 'limit': True}),
                           ('train_schedule', {'trains': ['G1'] * 11}),
                           ('emu_routing', {'train': 'G1', 'emu_no': 'CR400AF'}),
                           ('web_search', {'query': '新闻', 'url': 'https://example.org'}),
                           ('train_schedule', {'train': 'G1', 'date': '2026-02-30'}),
                           ('ticket_query', {'from_station': '北京', 'to_station': '上海', 'after_time': '29:00'})]:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                tools.validate(name, args)

    def test_card_actions(self):
        call = actions.resolve({'kind': 'emu_routing', 'query': 'CR400BF-5033', 'recent': True, 'date': None})[0]
        self.assertEqual(call['arguments']['emu_no'], 'CR400BF5033')
        self.assertTrue(call['arguments']['recent'])
        call = actions.resolve({'kind': 'train_schedule_batch', 'trains': ['g1', 'G2'], 'date': '2026-12-06'})[0]
        self.assertEqual(call['arguments']['trains'], ['G1', 'G2'])
        latest = actions.resolve({'kind': 'emu_routing', 'query': 'G1', 'date': None})[0]
        self.assertTrue(latest['arguments']['recent'])
        with self.assertRaises(ValueError):
            actions.resolve({'kind': 'web_search', 'url': 'https://example.org'})


class Execution(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await tools._CACHE.close()

    async def test_missing_or_invented_interval_never_queries(self):
        with patch.object(tools, '_invoke', new_callable=AsyncMock) as invoke:
            result = await tools.execute('ticket_query', {'train': 'G1'})
            self.assertEqual(result['status'], 'error')
            result = await tools.execute('ticket_query', {'from_station': '北京南', 'to_station': '上海虹桥'}, user_context='G1还有票吗')
            self.assertEqual(result['status'], 'error')
            invoke.assert_not_awaited()

    async def test_empty_ticket_is_empty_and_has_empty_card(self):
        receipt = ToolResult(ok=False, data={'availability_status': 'empty', 'from_station': '北京', 'to_station': '上海', 'train_date': '2026-12-06'}, shown=0)
        with patch.object(tools, '_invoke', new=AsyncMock(return_value=receipt)):
            result = await tools.execute('ticket_query', {'from_station': '北京', 'to_station': '上海', 'date': '2026-12-06', 'operation': 'availability'}, user_context='北京到上海')
        self.assertEqual(result['status'], 'empty')
        self.assertEqual(result['cards'][0]['availability']['status'], 'empty')
        self.assertEqual(result['cards'][0]['schema_version'], 2)

    async def test_fare_failure_keeps_availability(self):
        available = ToolResult(ok=True, data={'from_station': '北京', 'to_station': '上海', 'train_date': '2026-12-06',
            'trains': [{'train_no': 'G1', 'from_station': '北京', 'to_station': '上海', 'seats': {'second_class': '有'}}]}, sources=['12306'])
        async def invoke(name, args):
            return available if name == 'ticket.query' else ToolResult(ok=False, error='票价失败')
        with patch.object(tools, '_invoke', side_effect=invoke):
            result = await tools.execute('ticket_query', {'from_station': '北京', 'to_station': '上海', 'date': '2026-12-06'})
        self.assertEqual(result['status'], 'ok')
        self.assertTrue(result['observation']['partial'])
        self.assertTrue(any(c.get('availability', {}).get('status') == 'success' for c in result['cards']))
        self.assertTrue(any(c.get('error') == '票价失败' or c.get('fare_error') == '票价失败' for c in result['cards']))

    async def test_batch_partial_results_and_metadata(self):
        async def invoke(name, args):
            if args['train'] == 'G2': return ToolResult(ok=False, error='暂不可用')
            return ToolResult(ok=True, data={'train_code': 'G1', 'train_date': args['date'], 'source': '12306-realtime',
                'stops': [{'station_name': '北京南', 'arrive_time': '--', 'start_time': '07:00'}]})
        with patch.object(tools, '_invoke', side_effect=invoke):
            result = await tools.execute('train_schedule', {'trains': ['G1', 'G2'], 'date': '2026-12-06'})
        self.assertEqual(result['cards'][0]['status'], 'partial')
        self.assertEqual(result['cards'][0]['items'][0]['train_meta']['code'], 'G1')
        self.assertEqual(len(result['cards'][0]['items']), 2)

    async def test_future_routing_rejected_before_network(self):
        from app.tools.emu_routing import EmuRoutingTool
        with patch('app.tools.emu_routing.get_client', new_callable=AsyncMock) as client:
            result = await EmuRoutingTool().invoke({'train': 'G1', 'date': (railway_today() + timedelta(days=1)).isoformat()})
            self.assertEqual(result.status, 'error')
            client.assert_not_awaited()

    async def test_cancel_propagates(self):
        async def invoke(*args):
            raise asyncio.CancelledError
        with patch.object(tools, '_invoke', side_effect=invoke):
            with self.assertRaises(asyncio.CancelledError):
                await tools.execute('station_lookup', {'name': '北京'})

    async def test_static_identity_failure_and_reference_fallback_are_distinct(self):
        static = ToolResult(ok=True, data={'source': 'offline-cache', 'train_code': 'G1', 'realtime_error': '12306 拒绝请求'})
        with patch.object(tools, '_invoke', new=AsyncMock(return_value=static)):
            result = await tools.execute('train_schedule', {'train': 'G1', 'date': '2026-12-06'})
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['cards'][0]['status'], 'failed')
        self.assertEqual(result['cards'][0]['date'], '2026-12-06')
        self.assertEqual(result['cards'][0]['error'], '12306 拒绝请求')
        await tools._CACHE.close()
        reference = ToolResult(ok=True, data={'source': 'local-gtfs', 'train_code': 'G1', 'train_date': '2026-12-06',
            'stops_with_times': True, 'stops': [{'station_name': '北京南', 'start_time': '07:00'}],
            'realtime_error': '12306 拒绝请求'})
        with patch.object(tools, '_invoke', new=AsyncMock(return_value=reference)):
            result = await tools.execute('train_schedule', {'train': 'G1', 'date': '2026-12-06'})
        self.assertEqual(result['cards'][0]['status'], 'success')
        self.assertEqual(result['cards'][0]['time_basis'], 'reference')
        self.assertEqual(result['cards'][0]['realtime_status'], 'failed')
        self.assertEqual(len(result['cards'][0]['stops']), 1)

    async def test_confirmed_new_code_card_has_unique_effective_alias(self):
        async def invoke(name, args):
            return ToolResult(ok=True, data={'source': '12306-realtime', 'train_code': args['train'],
                'train_date': args['date'], 'stops': [{'station_name': '北京'}]})
        with patch.object(tools, '_invoke', side_effect=invoke):
            new = await tools.execute('train_schedule', {'train': 'V25', 'date': '2026-12-06'})
            historic = await tools.execute('train_schedule', {'train': 'V25', 'date': '2026-11-24'})
            reused = await tools.execute('train_schedule', {'train': 'Z61', 'date': '2026-12-06'})
        self.assertEqual(new['cards'][0]['train_meta']['reform_alias']['old'], 'K285')
        self.assertNotIn('reform_alias', historic['cards'][0]['train_meta'])
        self.assertNotIn('reform_alias', reused['cards'][0]['train_meta'])

    async def test_non_passenger_identifiers_never_enter_passenger_sources(self):
        from app.tools import _rt12306 as rt
        from app.tools.train_schedule import TrainScheduleTool
        from app.tools.ticket_query import TicketQueryTool
        from app.tools.ticket_price import TicketPriceTool
        with patch.object(TrainScheduleTool, '_train_identity', new_callable=AsyncMock) as identity, \
             patch.object(rt, 'resolve_station_code', new_callable=AsyncMock) as station, \
             patch.object(rt, 'query_ticket_prices', new_callable=AsyncMock) as prices:
            for code in ['DH1', 'DJ101', '71001', '0V25', 'AB123']:
                args = {'train': code, 'date': '2026-12-06', 'from_station': '北京', 'to_station': '上海'}
                for tool in [TrainScheduleTool(), TicketQueryTool(), TicketPriceTool()]:
                    result = await tool.invoke(args)
                    self.assertEqual(result.status, 'error')
            identity.assert_not_awaited()
            station.assert_not_awaited()
            prices.assert_not_awaited()

    async def test_shared_scope_limits_nested_batch_concurrency(self):
        active = peak = 0
        async def invoke(name, args):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.005)
                return ToolResult(ok=True, data={'train_code': args['train'], 'train_date': args['date'],
                    'source': '12306-realtime', 'stops': [{'station_name': '北京南'}]})
            finally:
                active -= 1
        with tools.execution_scope(), patch.object(tools, '_invoke', side_effect=invoke):
            await asyncio.gather(*(tools.execute('train_schedule', {
                'trains': [f'G{batch * 4 + i}' for i in range(1, 5)], 'date': '2026-12-06'}) for batch in range(4)))
        self.assertEqual(peak, 4)
        self.assertEqual(active, 0)

    async def test_alias_lookup_bidirectional_and_reused(self):
        old = await tools.execute('train_code_lookup', {'q': 'K285', 'date': '2026-12-06'})
        self.assertEqual(old['cards'][0]['items'][0]['new_code'], 'V25')
        new = await tools.execute('train_code_lookup', {'q': 'V25', 'date': '2026-12-06'})
        self.assertTrue(any(i['old_code'] == 'K285' for i in new['cards'][0]['items']))
        reused = await tools.execute('train_code_lookup', {'q': 'Z61', 'date': '2026-12-06'})
        self.assertTrue(reused['cards'][0]['ambiguous'])


if __name__ == '__main__':
    unittest.main()
