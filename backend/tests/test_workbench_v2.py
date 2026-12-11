"""Workbench and Agent share normalized inputs, cards and zero-model execution."""
from __future__ import annotations
import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
import httpx
from unittest.mock import AsyncMock, patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api.workbench import router
from app.agent_v2 import tools, actions, projection
from app.tools.base import ToolResult

DAY = '2026-12-06'
ROW = {'train': 'V25', 'direction': 'through', 'arrive_time': '15:20', 'depart_time': '15:25',
       'platform': '2', 'rolling_stock': '25G', 'bureau': '济南局'}


class Validation(unittest.TestCase):
    def test_alias_parameters_normalize_to_same_fingerprint(self):
        new = tools.validate('station_screen', {'station': '北京', 'window_start': '15:00', 'window_end': '17:00', 'date': DAY})
        old = tools.validate('station_screen', {'station': '北京', 'after_time': '15:00', 'before_time': '17:00', 'date': DAY})
        self.assertEqual(new, old)
        new = tools.validate('rail_route_mileage', {'mode': 'designated', 'line_name': '京沪线'})
        old = tools.validate('rail_route_mileage', {'mode': 'designated_line', 'line': '京沪线'})
        self.assertEqual(new, old)
        for args in [{'station': '北京', 'after_time': '12:00', 'window_start': '13:00'},
                     {'station': '北京', 'window_start': '17:00', 'window_end': '15:00'}]:
            with self.assertRaises(ValueError): tools.validate('station_screen', args)

    def test_extension_schemas_have_one_registry_and_support_large_ocr_text(self):
        names = {item['function']['name'] for item in tools.schemas()}
        self.assertTrue({'raillog_query', 'raillog_stats', 'raillog_propose_entry', 'build_spotting_window',
                         'plan_rail_transfer', 'ocr_extract'}.issubset(names))
        self.assertEqual(len(tools.validate('ocr_extract', {'text': '车票' * 1000})['text']), 2000)
        self.assertIsNone(tools._check(None, {'type': ['number', 'null']}, 'mileage_km'))
        with self.assertRaises(ValueError): tools._check(float('nan'), {'type': 'number'}, 'mileage_km')

    def test_ocr_action_envelope_uses_registered_capability(self):
        calls = actions.resolve({'tool': 'train_code_lookup', 'arguments': {'q': 'K285'}, 'label': '核验新旧号'})
        self.assertEqual(calls[0]['name'], 'train_code_lookup')
        self.assertEqual(calls[0]['arguments']['q'], 'K285')
        with self.assertRaises(ValueError):
            actions.resolve({'tool': 'raillog_confirm', 'arguments': {'confirmed': True}})

    def test_ticket_refresh_action_requires_interval_and_defaults_availability(self):
        result = actions.resolve({'kind': 'ticket_fare', 'train_code': 'G1', 'from_station': '北京南',
                                  'to_station': '上海虹桥', 'date': DAY})[0]
        self.assertEqual(result['name'], 'ticket_query')
        self.assertEqual(result['arguments']['operation'], 'availability')
        self.assertTrue(result['arguments']['refresh'])
        with self.assertRaises(ValueError):
            actions.resolve({'kind': 'ticket_fare', 'train_code': 'G1', 'date': DAY})


class Projection(unittest.TestCase):
    def receipt(self, tool, data, **kw):
        return {'tool': tool, 'status': 'ok', 'data': data, 'sources': ['source'],
                'query_context': {}, 'fetched_at': '2026-12-06T07:00:00Z', **kw}

    def test_station_all_deduplicates_through_and_retains_alias(self):
        args = {'station': '北京', 'date': DAY, 'direction': 'departure', '_requested_direction': 'all', 'limit': 20}
        payload = {'station': '北京', 'station_code': 'BJP', 'train_date': DAY, 'rows': [ROW], 'count_departure': 1, 'count_arrival': 1}
        receipt = self.receipt('station.screen', payload, query_context=args, total=1, shown=1)
        card = projection.project('station_screen', [receipt, receipt])[0]
        self.assertEqual(card['kind'], 'station_screen')
        self.assertEqual(card['shown'], 1)
        self.assertEqual(card['rows'][0]['train_meta']['reform_alias']['old'], 'K285')
        self.assertIsNone(card['rows'][0]['check_in_gate'])
        self.assertEqual(card['direction'], 'all')

    def test_station_empty_and_failed_are_different(self):
        for status, expected in [('empty', 'empty'), ('error', 'failed')]:
            card = projection.project('station_screen', [self.receipt('station.screen', None, status=status,
                 error='窗口或电报码无法区分', query_context={'station': '北京', 'date': DAY})])[0]
            self.assertEqual(card['status'], expected)
            self.assertEqual(card['rows'], [])
            self.assertEqual(card['date'], DAY)

    def test_route_mileage_confidence_and_modes(self):
        data = {'from_station': '北京', 'to_station': '上海', 'route': [
            {'station': '北京', 'line': '', 'km': 0, 'cum_km': 0, 'telecode': 'BJP'},
            {'station': '上海', 'line': '京沪线', 'km': 100, 'cum_km': 100, 'cum_from_total': False}]}
        for mode, public in [('high_speed_shortest', 'shortest'), ('designated_line', 'designated')]:
            card = projection.project('rail_route_mileage', [self.receipt('rail.line', data, query_context={'mode': mode})])[0]
            self.assertEqual(card['mode'], public)
            self.assertEqual(card['nodes'][1]['segment_km'], 100)
            self.assertFalse(card['total_km_confident'])
            self.assertIsNone(card['total_km'])
            self.assertIsNone(card['nodes'][0]['settlement_station'])

    def test_local_graph_geometry_is_preserved_in_route_card(self):
        data = {'source': 'local_osm_graph', 'from_station': '北京南', 'to_station': '上海虹桥',
                'total_km': 1303.2, 'total_km_confident': True,
                'route': [{'station': '北京南', 'km': 0, 'cum_km': 0},
                          {'station': '上海虹桥', 'line': '京沪高铁', 'km': 1303.2, 'cum_km': 1303.2, 'cum_from_total': True}]}
        card = projection.project('rail_route_mileage', [self.receipt('rail.line', data, query_context={'mode': 'high_speed_shortest'})])[0]
        self.assertEqual(card['mileage_basis'], 'osm_track_geometry')
        self.assertEqual(card['mode_label'], '铁路最短径路')
        self.assertEqual(card['total_km'], 1303.2)
        self.assertEqual(card['nodes'][-1]['station'], '上海虹桥')


class Execution(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await tools._CACHE.close()

    async def test_ticket_refresh_bypasses_tool_cache_and_uses_new_sale_snapshot(self):
        from app.tools.ticket_snapshot import refresh_key
        markers = []
        async def invoke(name, args):
            markers.append(refresh_key())
            return ToolResult(ok=True, data={'trains': [], 'train_date': DAY}, shown=0)
        args = {'from_station': '北京', 'to_station': '上海', 'date': DAY, 'refresh': True, 'operation': 'availability'}
        with patch.object(tools, '_invoke', side_effect=invoke):
            await tools.execute('ticket_query', args)
            await tools.execute('ticket_query', args)
        self.assertEqual(len(markers), 2)
        self.assertTrue(all(marker is not None for marker in markers))
        self.assertIsNot(markers[0], markers[1])

    async def test_all_screen_calls_both_boards(self):
        async def invoke(name, args):
            return ToolResult(ok=True, data={'station': '北京', 'train_date': DAY, 'rows': [ROW], 'direction': args['direction']}, total=1, shown=1)
        with patch.object(tools, '_invoke', side_effect=invoke) as mock:
            result = await tools.execute('station_screen', {'station': '北京', 'date': DAY})
        self.assertEqual(mock.await_count, 2)
        self.assertEqual({c.args[1]['direction'] for c in mock.await_args_list}, {'departure', 'arrival'})
        self.assertEqual(result['cards'][0]['shown'], 1)


class LocalCapabilityTransport(unittest.IsolatedAsyncioTestCase):
    async def test_journal_session_is_outer_metadata_and_local_guard_applies(self):
        from app.raillog.context import current_session
        app = FastAPI(); app.include_router(router, prefix='/api')
        recorded = []
        async def execute(name, args, **kwargs):
            recorded.append((current_session(), args))
            return {'status': 'ok', 'summary': '', 'sources': [], 'cards': [], 'observation': {}}
        args = {'date': DAY, 'train_code': 'G1', 'from_station': '北京', 'to_station': '上海'}
        with patch.object(tools, 'execute', side_effect=execute):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('127.0.0.1', 1234)), base_url='http://localhost') as client:
                response = await client.post('/api/capabilities/raillog_propose_entry?session_id=one', json=args)
                rejected = await client.post('/api/capabilities/raillog_propose_entry?session_id=one', json=args,
                                             headers={'Origin': 'https://outside.example'})
                forged = await client.post('/api/capabilities/raillog_propose_entry', json={**args, 'session_id': 'one'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(forged.status_code, 422)
        self.assertEqual(recorded, [('one', args)])
        self.assertIsNone(current_session())


class HttpContract(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(router, prefix='/api')
        self.client = TestClient(app)

    def test_get_and_agent_use_same_result(self):
        expected = {'status': 'ok', 'summary': '', 'sources': [], 'cards': [{'schema_version': 2, 'kind': 'station_screen'}], 'observation': {}}
        with patch.object(tools, 'execute', new=AsyncMock(return_value=expected)) as execute:
            response = self.client.get('/api/station-screen', params={'station': '北京', 'date': DAY, 'window_start': '15:00'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        self.assertEqual(execute.await_args.args[1]['after_time'], '15:00')

    def test_bad_query_is_422_and_does_not_execute(self):
        with patch.object(tools, 'execute', new_callable=AsyncMock) as execute:
            response = self.client.get('/api/rail-route', params={'mode': 'shortest', 'from_station': '北京'})
        self.assertEqual(response.status_code, 422)
        execute.assert_not_awaited()

    def test_rail_route_runs_offline_graph_through_http_and_v2_projection(self):
        from app.data import rail_graph
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / 'dict.db'
            with sqlite3.connect(db) as connection:
                connection.executescript(rail_graph.SCHEMA)
                connection.executemany('INSERT INTO rail_graph_node VALUES (?, 0, 0, ?, ?)',
                                       [(1, '北京南', 'VNP'), (2, '济南西', 'JGK'), (3, '上海虹桥', 'AOH')])
                connection.executemany('INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, 1, 350, 0)',
                                       [(1, 2, 406.2, '京沪高铁'), (2, 3, 897.0, '京沪高铁')])
            rail_graph.invalidate_cache()
            try:
                with patch.object(rail_graph, '_db_path', return_value=db), patch('app.tools.rail_line.RailLineTool._fetch', side_effect=AssertionError('offline route must not fetch')):
                    response = self.client.get('/api/rail-route', params={'from_station': '北京南', 'to_station': '上海虹桥', 'mode': 'shortest'})
                self.assertEqual(response.status_code, 200)
                card = response.json()['cards'][0]
                self.assertEqual(card['status'], 'success')
                self.assertEqual(card['mileage_basis'], 'osm_track_geometry')
                self.assertEqual(card['total_km'], 1303.2)
                self.assertEqual([node['station'] for node in card['nodes']], ['北京南', '济南西', '上海虹桥'])
            finally:
                rail_graph.invalidate_cache()

    def test_generic_capability_only_dispatches_registered_tools(self):
        with patch.object(tools, 'execute', new=AsyncMock(return_value=tools.failure('暂无数据'))) as execute:
            response = self.client.post('/api/capabilities/ocr_extract', json={'text': 'G1 2026-12-06'})
            rejected = self.client.post('/api/capabilities/raillog_confirm', json={'confirmed': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rejected.status_code, 422)
        execute.assert_awaited_once()

    def test_route_alias_and_backend_failure_envelope(self):
        expected = tools.failure('数据源不可用', 'rail_route_mileage')
        with patch.object(tools, 'execute', new=AsyncMock(return_value=expected)) as execute:
            response = self.client.get('/api/rail-route', params={'mode': 'designated', 'line_name': '京沪线'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'error')
        self.assertEqual(execute.await_args.args[1], {'mode': 'designated_line', 'line': '京沪线'})


if __name__ == '__main__': unittest.main()
