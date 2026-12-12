"""Offline integration through the same HTTP, agent and graph path used on the device."""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent_v2 import actions, tools
from app.api.workbench import router
from app.data import rail_graph
from app.tools import rail_line


class RouteExplorer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / 'rail.db'
        self.db = db
        with sqlite3.connect(db) as conn:
            conn.executescript(rail_graph.SCHEMA)
            conn.executemany('INSERT INTO rail_graph_node VALUES (?, ?, ?, ?, ?)', [
                (1, 32, 114, '甲', 'AAA'), (2, 30, 113, '乙', 'BBB'),
                (3, 31, 115, '丙', 'CCC'), (4, 30, 116, '丁', 'DDD'),
                (5, 31, 116, '孤站', 'EEE'),
            ])
            conn.executemany('INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, 0, 0, 0)', [
                (1, 2, 12.04, '甲乙线'), (2, 3, 15.04, '乙丙线'),
                (1, 3, 9.04, '捷径'), (3, 4, 14.04, '丙丁线'),
            ])
        rail_graph.invalidate_cache()
        self.addCleanup(rail_graph.invalidate_cache)
        self.enterContext(patch.object(rail_graph, '_db_path', return_value=db))
        self.enterContext(patch.object(rail_graph, '_telecode_lookup', return_value={}))
        self.fetch = self.enterContext(patch.object(rail_line.RailLineTool, '_fetch', new_callable=AsyncMock))
        self.fetch.side_effect = AssertionError("local route unexpectedly went online")
        app = FastAPI()
        app.include_router(router, prefix='/api')
        self.client = self.enterContext(TestClient(app))

    def test_ordered_waypoints_reach_card_and_model_without_geometry_duplication(self):
        query = {'from_station': '甲', 'via_stations': ['乙', '丙'], 'to_station': '丁'}
        reply = self.client.get('/api/rail-route', params=query)
        self.assertEqual(reply.status_code, 200)
        value = reply.json()
        self.assertEqual(value['status'], 'ok', value)
        card = value['cards'][0]
        self.assertEqual(card['via_stations'], ['乙', '丙'])
        self.assertEqual(card['mode'], 'shortest')
        self.assertEqual(card['total_km'], 41.1)  # Round after adding, not 12.0 + 15.0 + 14.0
        self.assertTrue(card['total_km_confident'])
        self.assertEqual(card['mileage_basis'], 'osm_track_geometry')
        self.assertEqual([r['station'] for r in card['nodes']], list("甲乙丙丁"))
        self.assertEqual([r['station'] for r in card['nodes'] if r['is_via']], ['乙', '丙'])
        self.assertEqual([card['geometry'][r['geometry_index']] for r in card['nodes']],
                         [[32, 114], [30, 113], [31, 115], [30, 116]])
        receipt = value['observation']['results'][0]
        self.assertNotIn('geometry', receipt['data'])
        self.assertEqual(receipt['data']['via_stations'], ['乙', '丙'])
        self.assertIn('甲 → 乙 → 丙 → 丁', receipt['text'])
        action = actions.resolve({'kind': 'rail_route', **query})[0]
        capability = self.client.post('/api/capabilities/' + action['name'], json=action['arguments'])
        self.assertEqual(capability.json()['cards'], value['cards'])
        self.fetch.assert_not_awaited()

    def test_round_trip_and_reverse_order(self):
        card = self.client.get('/api/rail-route', params={
            'from_station': '甲', 'via_stations': ['丙', '乙'], 'to_station': '甲',
        }).json()['cards'][0]
        self.assertEqual(card['total_km'], 36.1)
        self.assertEqual([r['station'] for r in card['nodes']], list('甲丙乙甲'))
        self.assertEqual(card['geometry'][0], card['geometry'][-1])
        self.fetch.assert_not_awaited()

    def test_missing_or_disconnected_via_never_falls_back_to_unconstrained_route(self):
        for via, missing in [(['乙', '孤站'], '乙 → 孤站'), (['不存在'], '不存在')]:
            with self.subTest(via=via):
                result = self.client.get('/api/rail-route', params={
                    'from_station': '甲', 'to_station': '丁', 'via_stations': via,
                }).json()
                self.assertEqual(result['status'], 'error')
                self.assertIn(missing, result['summary'])
                card = result['cards'][0]
                self.assertIsNone(card['total_km'])
                self.assertFalse(card['nodes'])
                self.assertFalse(card['geometry'])
                self.assertIsNone(card['mileage_basis'])
        self.fetch.assert_not_awaited()

    def test_incompatible_or_invalid_options_rejected_at_boundary(self):
        for extra in [
            {'via_stations': ['乙'] * 4}, {'via_stations': ['乙', '乙']}, {'via_stations': ['  ']},
            {'via_stations': ['甲']}, {'via_stations': ['丁']}, {'line_name': '甲乙线'},
            {'mode': 'designated', 'line_name': '甲乙线', 'via_stations': ['丙']},
        ]:
            with self.subTest(extra=extra):
                response = self.client.get('/api/rail-route', params={'from_station': '甲', 'to_station': '丁', **extra})
                self.assertEqual(response.status_code, 422)
        with self.assertRaises(ValueError):
            tools.validate('rail_route_mileage', {'from_station': '甲', 'to_station': '丁', 'via_stations': '丙'})
        self.fetch.assert_not_awaited()

    def test_query_does_not_run_on_event_loop(self):
        seen = []
        original = rail_graph.query_route
        def instrument(*args, **kwargs):
            seen.append(threading.get_ident())
            return original(*args, **kwargs)
        with patch.object(rail_graph, 'query_route', side_effect=instrument):
            result = asyncio.run(rail_line.RailLineTool().invoke({'from_station': '甲', 'to_station': '丁'}))
        self.assertTrue(result.ok)
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], threading.get_ident())
        self.assertEqual(result.data['total_km'], 23.1)

    def test_city_alias_never_changes_other_real_station_names(self):
        with sqlite3.connect(self.db) as conn:
            conn.executemany("UPDATE rail_graph_node SET station=? WHERE node_id=?", [
                ('北京', 1), ('沙河市', 2), ('沙河', 3), ('东海县', 4), ('沙河县', 5),
            ])
        with patch.object(rail_graph, '_load_graph', wraps=rail_graph._load_graph) as load:
            result = asyncio.run(rail_line.RailLineTool().invoke({
                'from_station': '北京市', 'to_station': '沙河市',
            }))
        load.assert_called_once()
        self.assertEqual(result.data['used_from'], '北京')
        self.assertEqual(result.data['used_to'], '沙河市')
        self.assertEqual(result.data['total_km'], 12)
        card = self.client.get('/api/rail-route', params={
            'from_station': '北京市', 'via_stations': ['沙河市站'], 'to_station': '东海县',
        }).json()['cards'][0]
        self.assertEqual(card['via_stations'], ['沙河市'])
        self.assertEqual(card['total_km'], 41.1)
        self.fetch.assert_not_awaited()
        # The full county name is disconnected. Never retry using the shorter hub.
        self.fetch.side_effect = None
        self.fetch.return_value = '<html></html>'
        result = asyncio.run(rail_line.RailLineTool().invoke({
            'from_station': '北京市', 'to_station': '沙河县',
        }))
        self.assertFalse(result.ok)
        self.assertEqual([args.args[:2] for args in self.fetch.await_args_list],
                         [('北京市', '沙河县'), ('北京', '沙河县')])

    def test_known_station_absent_or_ambiguous_in_graph_never_uses_shorter_alias(self):
        with sqlite3.connect(self.db) as conn:
            conn.execute('CREATE TABLE station_lookup(name,code)')
            conn.execute("INSERT INTO station_lookup VALUES ('丙县', 'GGG')")
            conn.executemany("INSERT INTO rail_graph_node VALUES (?, 31, 114, '丙市', ?)",
                             [(6, 'FFF'), (7, 'HHH')])
        for station in ['丙县', '丙市']:
            with self.subTest(station=station):
                self.assertIsNone(rail_graph.query_route('甲', station)[0])
                self.assertEqual(rail_graph.remote_station_names('甲', station), ('甲', station))
        with patch.object(rail_graph, '_load_graph', return_value=None):
            self.assertEqual(rail_graph.remote_station_names('北京市', '沙河市'), ('北京', '沙河市'))

    def test_remote_answers_require_the_exact_endpoints(self):
        self.fetch.side_effect = None
        self.fetch.return_value = """<table><tr><th>车站电报码</th></tr>
            <tr><td></td><td>甲</td><td>甲</td><td>AAA</td><td>0km</td></tr>
            <tr><td>甲乙线</td><td>乙</td><td>乙</td><td>BBB</td><td>12km/总12km</td></tr></table>"""
        data = self.client.get('/api/rail-route', params={'from_station': '甲', 'to_station': '乙南'}).json()
        self.assertEqual(data['status'], 'error')
        self.assertIn('起终点不符', data['summary'])
        self.assertIsNone(data['cards'][0]['total_km'])
        self.fetch.assert_awaited_once()

    def test_name_suggestions_are_local_and_station_aliases_cannot_trigger_a_self_query(self):
        with patch.object(rail_graph, '_load_graph', side_effect=AssertionError('loaded graph while typing')):
            response = self.client.get('/api/rail-route/suggestions', params={'q': 'aaa'})
            self.assertEqual(response.json()['suggestions'], [{'name': '甲', 'telecode': 'AAA'}])
            for params in [{'q': '甲', 'kind': 'unknown'}, {'q': '甲', 'limit': 21}, {'q': '甲' * 65}]:
                self.assertEqual(self.client.get('/api/rail-route/suggestions', params=params).status_code, 422)
        result = self.client.get('/api/rail-route', params={'from_station': 'AAA', 'to_station': '甲'}).json()
        self.assertEqual(result['status'], 'error')
        self.assertIn('相邻站点相同', result['summary'])
        self.fetch.assert_not_awaited()


class NamedLines(unittest.TestCase):
    def setUp(self):
        rail_line._LINE_CACHE.clear()
        self.addCleanup(rail_line._LINE_CACHE.clear)

    def test_line_cache_is_bounded_and_returns_independent_snapshots(self):
        for i in range(rail_line._LINE_CACHE_LIMIT + 1):
            rail_line._save_line((str(i), '', ''), {'stations': ['甲', '乙']})
        self.assertIsNone(rail_line._cached_line(('0', '', ''), 60))
        key = ('1', '', '')
        rail_line._cached_line(key, 60)['stations'].clear()
        self.assertEqual(rail_line._cached_line(key, 60)['stations'], ['甲', '乙'])
        self.assertIsNone(rail_line._cached_line(key, 0))

    def test_current_local_dictionary_beats_old_remote_cache_and_preserves_basis(self):
        rail_line._save_line(('新长线', '', ''), {'line': '已过期'})
        data = {'line': '新长线', 'from_station': '甲', 'to_station': '乙', 'stations': ['甲', '乙'],
                'route': [], 'source': 'local_jprailfan_dict', 'mileage_basis': 'passenger_tariff_route'}
        with patch.object(rail_graph, 'local_line_stations', return_value=data) as local:
            result = asyncio.run(rail_line.RailLineStationsTool().invoke({'line': '新长线'}))
        self.assertEqual(local.call_args.args, ('新长线',))
        self.assertEqual(result.data['line'], '新长线')
        self.assertIn('客运运价里程', result.note)
        self.assertNotIn('几何里程', result.note)

    def test_named_line_subset_never_returns_unrelated_full_list(self):
        self.assertEqual(rail_line._station_slice(list('甲乙丙丁'), '丙', '甲'), list('丙乙甲'))
        self.assertEqual(rail_line._station_slice(list('甲乙丙丁'), '甲', '戊'), [])

    def test_incomplete_line_keeps_known_termini_and_labels_coverage(self):
        local = {'line': '甲丁线', 'from_station': '甲', 'to_station': '乙', 'stations': ['甲', '乙'],
                 'is_partial': True, 'known_endpoints': ['甲', '丁'], 'mileage_basis': 'osm_track_geometry',
                 'route': [{'line': '', 'station': '甲', 'raw_mileage': '0km'},
                           {'line': '甲丁线', 'station': '乙', 'cum_from_total': True, 'cum_km': 15,
                            'raw_mileage': '15km/总15km'}]}
        with patch.object(rail_graph, 'local_line_stations', return_value=local):
            result = asyncio.run(tools.execute('rail_route_mileage', {'mode': 'designated', 'line_name': '甲丁线'}))
        card = result['cards'][0]
        self.assertTrue(card['is_partial'])
        self.assertEqual(card['status'], 'partial')
        self.assertEqual(card['known_endpoints'], ['甲', '丁'])
        self.assertIn('部分站序', card['note'])
        self.assertNotIn('全程', result['observation']['results'][0]['text'])


if __name__ == '__main__':
    unittest.main()
