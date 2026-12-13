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

    def _comparison(self, **fields):
        args = dict(mode='compare', from_station='甲', to_station='丁', **fields)
        result = self.client.get('/api/rail-route', params=args)
        self.assertEqual(result.status_code, 200, result.text[:300])
        data = result.json()
        self.fetch.assert_not_awaited()
        return data, data['cards'][0]

    def _line(self):
        with sqlite3.connect(self.db) as conn:
            conn.execute('CREATE TABLE line_station(line, seq, station, telecode, dist_from_start, dist_adjacent, region)')
            conn.executemany("INSERT INTO line_station VALUES ('甲丁线',?,?,NULL,?,NULL,'osm')",
                             [(1, '甲', 0), (2, '乙', 12.0), (3, '丙', 27.1), (4, '丁', 41.1)])
            conn.execute("UPDATE rail_graph_edge SET line_name='甲丁线' WHERE line_name != '捷径'")

    def test_compare_exact_original_edges_and_preserve_the_card_only_geometry(self):
        self._line()
        data, card = self._comparison(via_stations=['乙'], line_name='甲丁线')
        self.assertEqual(card['mode'], 'compare')
        self.assertEqual(card['status'], 'success')
        base, via, named = card['options']
        self.assertEqual((base['total_km'], via['total_km'], named['total_km']), (23.1, 41.1, 41.1))
        self.assertEqual(via['shared_km'], 14.0)
        self.assertEqual(via['delta_km'], 18.0)
        self.assertIn('丙', via['difference_note'])
        self.assertEqual([piece['role'] for piece in via['overlay']], ['baseline', 'shared', 'alternative'])
        self.assertEqual(via['overlay'][1]['points'], [[31.0, 115.0], [30.0, 116.0]])
        self.assertEqual(named['shared_km'], via['shared_km'])
        self.assertEqual(named['geometry'], via['geometry'])
        self.assertEqual(len(named['sources']), 2)
        evidence = data['observation']['results'][0]['data']['options']
        self.assertTrue(all('overlay' not in row and 'geometry' not in row for row in evidence))
        self.assertEqual(evidence[1]['stations'], list('甲乙丙丁'))
        self.assertEqual(evidence[1]['shared_km'], via['shared_km'])
        self.assertFalse(data['observation']['partial'])

    def test_two_station_hubs_on_one_track_vertex_keep_line_alignment(self):
        self._line()
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO rail_graph_node VALUES(6, 30.001, 113, '乙东', NULL)")
            conn.execute("INSERT INTO rail_graph_edge VALUES(6,2,0.1,'',0,0,0)")
            conn.execute("UPDATE line_station SET seq=seq+1 WHERE seq>2")
            conn.execute("INSERT INTO line_station VALUES('甲丁线',3,'乙东',NULL,12.0,NULL,'osm')")
        _, card = self._comparison(line_name='甲丁线')
        named = card['options'][1]
        self.assertEqual(named['shared_km'], 14.0)
        self.assertTrue(named['overlay'])
        self.assertFalse(named['geometry'])
        self.assertEqual([n['station'] for n in named['nodes']], ['甲', '乙', '乙东', '丙', '丁'])

    def test_tied_platform_alignments_keep_mileage_without_unverified_overlay(self):
        self._line()
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO rail_graph_node VALUES(6, 32.001, 114, NULL, NULL)")
            conn.execute("INSERT INTO rail_graph_edge VALUES(1,6,0.1,'',0,0,0)")
            conn.execute("INSERT INTO rail_graph_edge VALUES(6,2,12.04,'甲丁线',0,0,0)")
        _, card = self._comparison(line_name='甲丁线')
        named = card['options'][1]
        self.assertEqual(named['total_km'], 41.1)
        self.assertEqual(named['delta_km'], 18)
        self.assertNotIn('overlay', named)
        self.assertNotIn('shared_km', named)
        self.assertIn('未能逐站核对', named['difference_note'])

    def test_comparison_only_shows_confirmed_same_basis_and_complete_distances(self):
        self._line()
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE line_station SET region='社区'")
        _, card = self._comparison(line_name='甲丁线')
        named = card['options'][1]
        self.assertIn('口径不同', named['difference_note'])
        self.assertEqual(named['total_km'], 41.1)
        self.assertNotIn('delta_km', named)
        self.assertNotIn('overlay', named)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE line_station SET region='osm'")
            conn.execute('UPDATE line_station SET seq=6 WHERE station="丁"')
        _, card = self._comparison(line_name='甲丁线')
        self.assertEqual(card['status'], 'partial')
        self.assertNotIn('delta_km', card['options'][1])
        self.assertNotIn('overlay', card['options'][1])
        with sqlite3.connect(self.db) as conn:
            conn.execute('UPDATE line_station SET seq=4 WHERE station="丁"')
            conn.execute('UPDATE line_station SET dist_from_start=15 WHERE station="乙"')
        _, card = self._comparison(line_name='甲丁线')
        self.assertEqual(card['options'][1]['delta_km'], 18)
        self.assertNotIn('overlay', card['options'][1])
        self.assertIn('逐站核对', card['options'][1]['difference_note'])

    def test_compare_missing_alternatives_do_not_erase_baseline_and_invalid_queries_are_local(self):
        data, card = self._comparison(via_stations=['不存在'], line_name='缺失线')
        self.assertEqual([o['status'] for o in card['options']], ['success', 'failed', 'failed'])
        self.assertTrue(data['observation']['partial'])
        self.assertEqual(card['status'], 'partial')
        self.assertEqual(card['options'][0]['total_km'], 23.1)
        for args in ({}, {'from_station': '甲', 'to_station': '丁'},
                     {'from_station': '甲', 'to_station': '甲', 'via_stations': ['乙']},
                     {'from_station': '甲', 'to_station': '丁', 'via_stations': ['乙'] * 4}):
            self.assertEqual(self.client.get('/api/rail-route', params=dict(mode='compare', **args)).status_code, 422)
        self.fetch.assert_not_awaited()

    def test_compare_same_course_and_backtrack_count_each_directed_edge_once(self):
        _, same = self._comparison(via_stations=['丙'])
        option = same['options'][1]
        self.assertEqual((option['delta_km'], option['shared_km']), (0.0, 23.1))
        self.assertEqual([piece['role'] for piece in option['overlay']], ['shared'])
        self.assertIn('完全重合', option['difference_note'])
        _, detour = self._comparison(via_stations=['丙', '甲'])
        option = detour['options'][1]
        self.assertEqual(option['shared_km'], 23.1)
        self.assertEqual(option['delta_km'], 18.1)
        self.assertEqual([piece['role'] for piece in option['overlay']], ['shared', 'alternative'])
        self.assertIn('绕行', option['difference_note'])

    def test_compare_retries_when_graph_and_line_versions_change(self):
        self._line()
        read = rail_graph.local_line_stations
        calls = []
        def change_once(*args, **kwargs):
            value = read(*args, **kwargs)
            calls.append(True)
            if len(calls) == 1:
                with sqlite3.connect(self.db) as conn:
                    conn.execute("UPDATE rail_graph_edge SET dist_km=11.0 WHERE line_name='捷径'")
            return value
        with patch.object(rail_graph, 'local_line_stations', side_effect=change_once):
            _, card = self._comparison(line_name='甲丁线')
        self.assertEqual(len(calls), 2)
        self.assertEqual(card['options'][0]['total_km'], 25.0)
        self.assertEqual(card['options'][1]['delta_km'], 16.1)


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
