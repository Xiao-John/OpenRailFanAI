"""Measure local memory retrieval with temporary data, without model/network calls."""
import json
import math
from pathlib import Path
import statistics
import tempfile
import time
from app.memory_v2.store import Store


def benchmark():
    with tempfile.TemporaryDirectory() as directory:
        store=Store(Path(directory)/'memory.db')
        for i in range(1000):
            draft=store.propose('fixture', fields={'text':f'铁路旅行偏好，喜欢观察列车与车站，记录编号 item{i}', 'tags':[f'item{i}']})
            store.confirm('fixture', draft['draft_id'], True)
        store.set_enabled(True)
        result={'scope':'local SQLite retrieval; temporary 1000-record fixture, no model/network/UI', 'records':1000, 'samples':30, 'cases':{}}
        for label,query in [('specific','item500'),('broad','铁路旅行'),('unrelated','火星气象')]:
            store.retrieve(query)
            samples=[]
            for _ in range(30):
                started=time.perf_counter(); response=store.retrieve(query)
                samples.append((time.perf_counter()-started)*1000)
                assert len(response['records'])<=8
            result['cases'][label]={'median_ms':round(statistics.median(samples),3), 'p95_ms':round(sorted(samples)[math.ceil(.95*len(samples))-1],3), 'returned':len(response['records'])}
        return result


if __name__=='__main__':
    print(json.dumps(benchmark(),ensure_ascii=False,indent=2))
