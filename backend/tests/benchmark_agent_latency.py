"""Offline latency benchmark; no model, HTTP server, or external data required.

Run: PYTHONPATH=backend backend/.venv/bin/python backend/tests/benchmark_agent_latency.py
Measures runtime and serialized API body iteration separately. This deliberately
excludes TCP/proxy buffering, Android rendering and real provider latency.
first_event includes status events; first_card is the first validated display_result.
Cancellation starts when consumer cancellation/disconnection is requested and ends
only after both consumer and fake upstream have closed. No unvalidated body deltas
are emitted by the fake model. Each reported metric has at least 20 samples.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
import json
import math
import statistics
import time
from unittest.mock import patch

from app.agent_v2 import runtime
from app.api import chat
from app.llm import client
from app.models import ChatRequest


CAPABILITIES = []


class Request:
    client = None
    disconnected = False

    async def is_disconnected(self):
        return self.disconnected


def elapsed(start):
    return (time.perf_counter() - start) * 1000


async def collect(surface, request=None):
    if surface == 'runtime':
        async for event in runtime.run_stream('查 G1 和 G2', client_capabilities=CAPABILITIES):
            yield event
    else:
        response = await chat.chat_stream(ChatRequest(message='查 G1 和 G2', client_capabilities=CAPABILITIES), request or Request())
        async for frame in response.body_iterator:
            yield json.loads(frame.removeprefix('data: ').strip())


async def completion(surface, delays):
    turns = 0

    async def model(*args, **kwargs):
        nonlocal turns
        turns += 1
        await asyncio.sleep(delays['model_first' if turns == 1 else 'model_final'] / 1000)
        calls = [{'id': train, 'name': 'train_schedule', 'arguments': {'train': train}}
                 for train in ('G1', 'G2')] if turns == 1 else []
        yield {'type': 'turn', 'tool_calls': calls, 'answer': '结果见查询卡片。', 'usage_available': True}

    async def tool(name, arguments, **kwargs):
        train = arguments['train']
        await asyncio.sleep(delays['tool_fast' if train == 'G1' else 'tool_slow'] / 1000)
        return {'status': 'ok', 'summary': '查询完成', 'sources': ['benchmark:fixture'],
                'observation': {}, 'cards': [{'kind': 'train_schedule', 'status': 'success',
                                             'train_code': train, 'time_basis': 'stations_only'}]}

    observed, cards, done_count = {}, [], 0
    with patch.object(client, 'stream_agent_turn', side_effect=model), patch.object(runtime.tools, 'execute', side_effect=tool):
        start = time.perf_counter()
        async for event in collect(surface):
            now = elapsed(start)
            observed.setdefault('first_event_ms', now)
            if event['type'] == 'display_result':
                observed.setdefault('first_card_ms', now)
                cards.append(event['card'])
            if event['type'] == 'done':
                observed['done_ms'] = now
                done_count += 1
                assert event['display_results'] == cards, 'Final cards differ from progressively published cards'
                assert not event.get('error'), event.get('error')
    assert done_count == 1 and len(cards) == 2
    assert cards[0]['train_code'] == 'G1', 'Fast card blocked behind slow tool'
    assert observed['first_event_ms'] <= observed['first_card_ms'] < observed['done_ms']
    return observed


async def cancellation(surface, phase, offset_ms):
    started, closed = asyncio.Event(), asyncio.Event()
    request = Request()

    async def model(*args, **kwargs):
        if phase == 'tool':
            yield {'type': 'turn', 'tool_calls': [{'id': 'G1', 'name': 'train_schedule',
                                                 'arguments': {'train': 'G1'}}], 'usage_available': True}
        else:
            started.set()
            try:
                await asyncio.Future()
            finally:
                closed.set()
            yield {}  # async generator, deliberately no output while blocked

    async def tool(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            closed.set()

    async def consume():
        async for _ in collect(surface, request):
            pass

    with patch.object(client, 'stream_agent_turn', side_effect=model), patch.object(runtime.tools, 'execute', side_effect=tool):
        consumer = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.sleep(offset_ms / 1000)
            start = time.perf_counter()
            if surface == 'api':
                request.disconnected = True
            else:
                consumer.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.wait_for(consumer, 2)
            assert closed.is_set(), 'Cancellation returned before upstream cleanup'
            return elapsed(start)
        finally:
            if not consumer.done():
                consumer.cancel()
            with suppress(asyncio.CancelledError):
                await consumer


def aggregate(values):
    ordered = sorted(values)
    return {'n': len(values), 'median_ms': round(statistics.median(values), 3),
            'p95_ms': round(ordered[math.ceil(len(values) * .95) - 1], 3)}


async def main(samples, delays):
    report = {'samples_per_metric': samples, 'client_capabilities': CAPABILITIES, 'fixture_delays_ms': delays,
              'p95_method': 'nearest rank', 'scope': 'in-process runtime/API serialization; excludes network and UI',
              'results': {}}
    for surface in ('runtime', 'api'):
        # Warm imports and schema registration outside the measured samples.
        await completion(surface, {key: 0 for key in delays})
        runs = [await completion(surface, delays) for _ in range(samples)]
        metrics = {key: aggregate([run[key] for run in runs]) for key in runs[0]}
        for phase in ('model', 'tool'):
            values = [await cancellation(surface, phase, (index % 10) * 9)
                      for index in range(samples)]
            metrics[f'cancel_{phase}_ms'] = aggregate(values)
        report['results'][surface] = metrics
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--status-events', action='store_true')
    parser.add_argument('--samples', type=int, default=20)
    parser.add_argument('--delay-scale', type=float, default=1)
    args = parser.parse_args()
    CAPABILITIES = ["interaction_timing_v1"] if args.status_events else []
    if args.samples < 20 or not math.isfinite(args.delay_scale) or args.delay_scale <= 0:
        parser.error('samples must be >=20 and delay-scale must be finite and >0')
    delays = {key: value * args.delay_scale for key, value in
              {'model_first': 30, 'tool_fast': 20, 'tool_slow': 60, 'model_final': 40}.items()}
    asyncio.run(main(args.samples, delays))
