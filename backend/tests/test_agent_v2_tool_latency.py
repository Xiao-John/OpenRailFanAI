"""Deterministic IO latency, snapshot freshness and cancellation regression checks."""
import asyncio
from collections import Counter
import time
import unittest
from unittest.mock import patch

import httpx

from app.agent_v2 import tools
from app.dates import railway_today
from app.tools import ticket_snapshot as snapshot
from app.tools.base import ToolResult


class TicketLatency(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.args = {'from_station':'北京南','to_station':'上海虹桥',
                     'date':railway_today().isoformat(),'operation':'both','refresh':True}
        # Initialize configuration/provider scope before timing IO/cancellation.
        # Cold synchronous provider imports can consume the one-second IO gate.
        tools.query_scope()
        await tools._CACHE.close()
        self.addAsyncCleanup(tools._CACHE.close)

    async def test_parallel_fixed_delay_against_serial_control(self):
        async def slow(name,args):
            await asyncio.sleep(.12)
            return {'tool':name,'status':'ok'}
        start=time.perf_counter()
        expected=[await slow(name,self.args) for name in ('ticket.query','ticket.price')]
        serial=time.perf_counter()-start
        with patch.object(tools,'_receipt',side_effect=slow):
            start=time.perf_counter()
            result=await tools._execute('ticket_query',self.args,None)
            parallel=time.perf_counter()-start
        self.assertEqual(result,expected)
        self.assertLess(parallel,serial*.8)
        print(f'fixed 120ms branches: serial={serial*1000:.1f}ms parallel={parallel*1000:.1f}ms')

    async def test_shared_rows_and_refresh_remain_fresh(self):
        calls=Counter(); identities=[]
        async def handler(request):
            phase='rows' if request.url.path.endswith('queryI') else 'init'
            calls[phase]+=1
            await asyncio.sleep(.02)
            return httpx.Response(200,json={'status':True,'data':{'result':[str(calls['rows'])]}})
        async def invoke(name,args):
            identities.append((snapshot.scope_key(),snapshot.refresh_key()))
            rows=await snapshot.query_rows('VNP','AOH',args['date'])
            return ToolResult(ok=True,data=rows)
        @snapshot.request_scope
        async def run():
            first=await tools._execute('ticket_query',self.args,None)
            second=await tools._execute('ticket_query',self.args,None)
            return first,second
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with patch.dict('os.environ',{'APP_VARIANT':'main'}), \
                 patch.object(snapshot.get_settings(),'main_ticket_shared_rows_enabled',True), \
                 patch.object(snapshot,'get_client',return_value=client),patch.object(tools,'_invoke',side_effect=invoke):
                first,second=await run()
        self.assertEqual(calls,{'init':2,'rows':2})
        self.assertEqual(first[0]['data'],first[1]['data'])
        self.assertEqual(second[0]['data'],second[1]['data'])
        self.assertNotEqual(first[0]['data']['rows'],second[0]['data']['rows'])
        self.assertEqual(identities[0],identities[1])
        self.assertEqual(identities[2],identities[3])
        self.assertIsNot(identities[0][1],identities[2][1])
        self.assertFalse(snapshot.active())

    async def test_failure_preserves_other_receipt_and_single_modes(self):
        async def invoke(name,args):
            if name=='ticket.price':raise RuntimeError('upstream unavailable')
            return ToolResult(ok=True,data={'trains':[{'train_code':'G1'}]})
        with patch.object(tools,'_invoke',side_effect=invoke):
            result=await tools._execute('ticket_query',self.args,None)
            self.assertEqual([r['status'] for r in result],['ok','error'])
            for operation,target in [('availability','ticket.query'),('fare','ticket.price')]:
                result=await tools._execute('ticket_query',{**self.args,'operation':operation},None)
                self.assertEqual([r['tool'] for r in result],[target])

    async def test_request_gate_bounds_parallel_children(self):
        active=peak=0
        async def invoke(name,args):
            nonlocal active,peak
            active+=1;peak=max(peak,active)
            try:
                await asyncio.sleep(.02)
                return ToolResult(ok=True)
            finally:active-=1
        with patch.object(tools,'_invoke',side_effect=invoke),tools.execution_scope():
            await asyncio.gather(*(tools._execute('ticket_query',{**self.args,'from_station':str(i)},None) for i in range(8)))
        self.assertEqual(peak,4)
        self.assertEqual(active,0)

    async def test_cancel_reaps_both_children(self):
        started=asyncio.Event();active=set();finished=set()
        async def invoke(name,args):
            active.add(name)
            if len(active)==2:started.set()
            try:await asyncio.Event().wait()
            finally:finished.add(name)
        with patch.object(tools,'_invoke',side_effect=invoke):
            task=asyncio.create_task(tools._execute('ticket_query',self.args,None))
            try:
                await asyncio.wait_for(started.wait(),1)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(finished,{'ticket.query','ticket.price'})
        self.assertFalse(tools._CACHE._flights)


if __name__=='__main__':unittest.main()
