"""Offline composite workflows: no inferred stations, times, fares or paths."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import unittest
from unittest.mock import patch

from app.agent_v2 import workflows, tools, actions
from app.dates import railway_today

TODAY=railway_today().isoformat()


def receipt(tool,data=None,status='ok',cards=None,**extra):
    return {'status':status,'summary':status,'sources':['https://source.example/'+tool], 'cards':cards or [],
            'observation':{'results':[{'tool':tool,'status':status,'data':data or {},'sources':['https://source.example/'+tool],**extra}]}}


def station(query):
    return receipt('station.lookup',{'stations':[{'name':query,'code':query+'CODE'}]})


def ticket(origin,destination,day,code,start,arrive,duration,price='100'):
    card={'kind':'ticket_fare','status':'success','train_code':code,'date':day,'from_station':origin,'to_station':destination,
          'start_time':start,'arrive_time':arrive,'duration':duration,'availability':{'status':'success','seats':[]},
          'fare_status':'success' if price else 'failed','prices':[{'seat':'二等座','amount':price}] if price else [],'sources':['12306']}
    return receipt('ticket.query',cards=[card])


class Workflows(unittest.IsolatedAsyncioTestCase):
    async def run_workflow(self,name,args,fake):
        calls=[]
        async def invoke(tool,params,**kw):
            calls.append((tool,dict(params)))
            return await fake(tool,params)
        with patch.object(tools,'execute',side_effect=invoke):
            result=await workflows.execute(name,args)
        return result,calls

    async def test_spot_without_exact_station_requires_clarification(self):
        async def fake(name,args):
            if name=='station_lookup':
                return receipt('station.lookup',{'stations':[{'name':'附近站','code':'ABC'}]})
            return receipt('photo.spot',{'spot_docs':[{'title':'真实公园攻略','scope':'某城市'}]})
        result,calls=await self.run_workflow('build_spotting_window',{'station_or_spot':'某公园','date':TODAY,'start_time':'15:00','end_time':'17:00'},fake)
        self.assertEqual(result['cards'][0]['status'],'clarification')
        self.assertFalse(any(name=='station_screen' for name,_ in calls))
        self.assertTrue(result['cards'][0]['spot_docs'])

    async def test_future_window_uses_station_times_without_routing(self):
        tomorrow=(railway_today()+timedelta(days=1)).isoformat()
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            if name=='photo_spot_search':return receipt('photo.spot',status='empty')
            if name=='station_screen':return receipt('station.screen',{'station':'北京南','train_date':tomorrow,'direction':args['direction'],
                'rows':[{'train':'G1','depart_time':'15:30','arrive_time':'15:20','rolling_stock':'CR400AF'}]})
            if name=='train_code_lookup':return receipt('train_code_lookup',{'exact_matches':[]})
            raise AssertionError('future routing called')
        result,calls=await self.run_workflow('build_spotting_window',{'station_or_spot':'北京南','date':tomorrow,'start_time':'15:00','end_time':'16:00'},fake)
        card=result['cards'][0]
        self.assertEqual(len(card['items']),2)
        self.assertIsNone(card['items'][0]['spot_pass_time'])
        self.assertEqual(card['items'][0]['time_basis'],'station_planned')
        self.assertFalse(any(name=='emu_routing' for name,_ in calls))

    async def test_empty_board_remains_empty(self):
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            return receipt('station.screen' if name=='station_screen' else 'photo.spot',status='empty')
        result,_=await self.run_workflow('build_spotting_window',{'station_or_spot':'北京南','date':TODAY,'start_time':'15:00','end_time':'16:00'},fake)
        self.assertEqual(result['status'],'empty')
        self.assertEqual(result['cards'][0]['items'],[])

    async def test_spotting_partial_keeps_successful_direction(self):
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            if name=='photo_spot_search':return receipt('photo.spot',status='empty')
            if name=='station_screen':
                if args['direction']=='arrival':return receipt('station.screen',status='error')
                return receipt('station.screen',{'station':'北京南','train_date':TODAY,'direction':'departure','rows':[{'train':'Z1','depart_time':'15:30'}]})
            return receipt('train_code_lookup',{'exact_matches':[]})
        result,_=await self.run_workflow('build_spotting_window',{'station_or_spot':'北京南','date':TODAY,'start_time':'15:00','end_time':'16:00'},fake)
        self.assertEqual(result['cards'][0]['status'],'partial')
        self.assertEqual(result['cards'][0]['items'][0]['train_code'],'Z1')

    async def test_direct_only_does_not_invent_transfer_station(self):
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            return ticket('北京南','上海虹桥',TODAY,'G1','08:00','12:30','04:30')
        result,calls=await self.run_workflow('plan_rail_transfer',{'origin':'北京南','destination':'上海虹桥','date':TODAY},fake)
        card=result['cards'][0]
        self.assertEqual(card['coverage']['search_scope'],'direct_only')
        self.assertEqual(len([1 for name,_ in calls if name=='ticket_query']),1)
        item=card['items'][0]
        self.assertIsNone(item['transfer'])
        self.assertEqual(item['total_duration_min'],270)
        self.assertIsNone(item['total_mileage_km'])
        self.assertEqual(item['reference_total_price'],'100')

    async def test_cross_midnight_actual_duration_and_short_transfer(self):
        tomorrow=(railway_today()+timedelta(days=1)).isoformat()
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            if args['from_station']=='甲站':return ticket('甲站','乙站',TODAY,'G1','23:30','00:30','01:00',price=None)
            if args['date']==tomorrow:return ticket('乙站','丙站',tomorrow,'G2','00:45','02:00','01:15')
            return receipt('ticket.query',status='empty')
        result,calls=await self.run_workflow('plan_rail_transfer',{'origin':'甲站','destination':'丙站','via_station':'乙站','date':TODAY,'min_transfer_min':10},fake)
        card=result['cards'][0];item=card['items'][0]
        self.assertEqual(item['transfer']['interval_min'],15)
        self.assertTrue(item['transfer']['risk'])
        self.assertEqual(item['total_duration_min'],150)
        self.assertEqual(item['legs'][0]['arrival_day_offset'],1)
        self.assertIsNone(item['reference_total_price'])
        self.assertEqual(card['status'],'partial')
        self.assertTrue(any(args.get('date')==tomorrow for name,args in calls if name=='ticket_query'))
        for leg,day,code,origin,destination in zip(item['legs'],[TODAY,tomorrow],['G1','G2'],['甲站','乙站'],['乙站','丙站']):
            action=leg['raillog_action']
            self.assertEqual(action,{'tool':'raillog_propose_entry','arguments':{
                'operation':'create','date':day,'train_code':code,'from_station':origin,'to_station':destination},
                'label':'生成运转记录草稿'})
            resolved=actions.resolve(action)
            self.assertEqual(resolved[0]['name'],'raillog_propose_entry')
            self.assertNotIn('mileage_km',resolved[0]['arguments'])

    async def test_cross_station_interval_does_not_guess_travel_time(self):
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            if args['from_station']=='甲站':return ticket('甲站','乙站',TODAY,'G1','08:00','09:00','01:00')
            if args['date']==TODAY:return ticket('乙南','丙站',TODAY,'G2','10:30','12:00','01:30')
            return receipt('ticket.query',status='empty')
        result,_=await self.run_workflow('plan_rail_transfer',{'origin':'甲站','destination':'丙站','via_station':'乙站','via_departure_station':'乙南','date':TODAY},fake)
        transfer=result['cards'][0]['items'][0]['transfer']
        self.assertTrue(transfer['cross_station'])
        self.assertEqual(transfer['interval_min'],90)
        self.assertIsNone(transfer['station_transfer_travel_min'])
        self.assertTrue(transfer['risk'])
        self.assertEqual(result['cards'][0]['items'][0]['legs'][1]['raillog_action']['arguments']['from_station'],'乙南')

    async def test_missing_duration_is_not_assumed_one_day(self):
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            return ticket('甲站','丙站',TODAY,'G1','23:00','01:00','')
        result,_=await self.run_workflow('plan_rail_transfer',{'origin':'甲站','destination':'丙站','date':TODAY},fake)
        self.assertEqual(result['cards'][0]['items'],[])
        self.assertEqual(result['cards'][0]['coverage']['rejected_incomplete_rows'],1)

    async def test_failed_second_leg_preserves_first_leg_as_partial(self):
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            if args['from_station']=='甲站':return ticket('甲站','乙站',TODAY,'G1','08:00','09:00','01:00')
            return receipt('ticket.query',status='error')
        result,_=await self.run_workflow('plan_rail_transfer',{'origin':'甲站','destination':'丙站','via_station':'乙站','date':TODAY},fake)
        card=result['cards'][0]
        self.assertEqual(card['status'],'partial')
        self.assertEqual(card['items'],[])
        self.assertEqual(card['partial_legs'][0]['train_code'],'G1')
        self.assertEqual(card['partial_legs'][0]['raillog_action']['arguments'],{
            'operation':'create','date':TODAY,'train_code':'G1','from_station':'甲站','to_station':'乙站'})

    async def test_preferences_filter_real_records_and_report_coverage(self):
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            return ticket('甲站','丙站',TODAY,'Z1','08:00','09:00','01:00')
        result,_=await self.run_workflow('plan_rail_transfer',{'origin':'甲站','destination':'丙站','date':TODAY,'prefer_emu':True},fake)
        self.assertEqual(result['cards'][0]['items'],[])
        self.assertEqual(result['cards'][0]['coverage']['preferences_applied'],{'prefer_emu':True})

    async def test_child_concurrency_is_bounded(self):
        active=peak=0
        async def fake(name,args):
            nonlocal active,peak
            active+=1;peak=max(peak,active)
            try:
                await asyncio.sleep(0.001)
                if name=='station_lookup':return station(args['name'])
                if name=='photo_spot_search':return receipt('photo.spot',status='empty')
                if name=='station_screen':return receipt('station.screen',{'station':'北京南','train_date':TODAY,'direction':args['direction'],
                    'rows':[{'train':f'G{i}','depart_time':'15:30','arrive_time':'15:20'} for i in range(1,21)]})
                if name=='train_code_lookup':return receipt('train_code_lookup',{'exact_matches':[]})
                return receipt('emu.routing',{'records':[]})
            finally:active-=1
        result,_=await self.run_workflow('build_spotting_window',{'station_or_spot':'北京南','date':TODAY,'start_time':'15:00','end_time':'16:00','limit':20},fake)
        self.assertLessEqual(peak,4)
        self.assertEqual(len(result['cards'][0]['items']),20)
        self.assertTrue(result['cards'][0]['coverage']['truncated'])

    async def test_cancel_reaps_child_calls(self):
        started=asyncio.Event();stopped=asyncio.Event()
        async def fake(name,args,**kw):
            if name=='station_lookup':return station(args['name'])
            if name=='photo_spot_search':return receipt('photo.spot',status='empty')
            started.set()
            try:await asyncio.Event().wait()
            finally:stopped.set()
        with patch.object(tools,'execute',side_effect=fake):
            task=asyncio.create_task(workflows.execute('build_spotting_window',{'station_or_spot':'北京南','date':TODAY,'start_time':'15:00','end_time':'16:00'}))
            await asyncio.wait_for(started.wait(),1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
            self.assertTrue(stopped.is_set())

    async def test_timeout_preserves_completed_first_leg_card(self):
        # Expire the real asyncio deadline once the first leg has been recorded.
        # A fixed 30 ms budget can expire during station lookup on a busy host.
        deadline = asyncio.timeout(5)
        async def fake(name,args):
            if name=='station_lookup':return station(args['name'])
            if args['from_station']=='甲站':return ticket('甲站','乙站',TODAY,'G1','08:00','09:00','01:00')
            deadline.reschedule(asyncio.get_running_loop().time())
            await asyncio.Event().wait()
        with patch.object(workflows.asyncio, 'timeout', return_value=deadline):
            result,_=await self.run_workflow('plan_rail_transfer',{'origin':'甲站','destination':'丙站','via_station':'乙站','date':TODAY},fake)
        self.assertTrue(deadline.expired())
        self.assertEqual(result['cards'][0]['status'],'partial')
        self.assertTrue(result['cards'][0]['coverage']['timed_out'])
        self.assertEqual(result['cards'][1]['train_code'],'G1')


if __name__=='__main__':unittest.main()
