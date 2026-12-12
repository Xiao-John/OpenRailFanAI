"""Observe persistent jobs without coupling their lifetime to an HTTP/SSE request."""
import asyncio
import json

from app.updates import dictionary, data_pack, github


async def events(service, job_id):
    previous = None
    while True:
        job = await dictionary.run_io(service.store.job, job_id)
        if job is None:
            yield {'type':'error','code':'not_found','message':'数据更新任务不存在'}
            return
        state=job['state']
        if state == 'succeeded':
            event = {'type': 'done', 'job_id': job_id, 'dataset': job['dataset'],
                     'mode': job['mode'], **job['result']}
            if job['dataset'] in ('gtfs', 'pack'):
                updater = data_pack if job['dataset'] == 'pack' else dictionary
                event['component'] = 'data_pack' if job['dataset'] == 'pack' else 'dictionary'
                event['current'] = await dictionary.run_io(updater.local, service.target)
                # Legacy Android apply endpoints understand updated/unchanged.
                # Earlier workers recorded a no-op apply as a check.
                if job['mode'] == 'apply' and event['status'] == 'checked':
                    event['status'] = 'unchanged'
                elif event['status'] == 'recovered':
                    event.update(status='updated', recovered=True)
            yield event
            return
        if state in ('failed','retry_wait'):
            yield {'type':'error','job_id':job_id,'code':job['error_code'],
                   'state':state,'next_run_at':job['next_run_at'] if state=='retry_wait' else None,
                   'message':'更新任务等待重试，可按任务编号查看状态' if state=='retry_wait' else '更新失败，请查看数据任务状态'}
            return
        progress=job['payload'].get('progress') or {'stage':{'queued':'check','checking':'check','downloading':'download','validating':'validate','installing':'commit'}.get(state,state)}
        identity=(state,json.dumps(progress,sort_keys=True))
        if previous != identity:
            yield {'type':'progress','job_id':job_id,**progress}
            previous=identity
        else:
            yield None
        await asyncio.sleep(1)


async def stream(service,job_id):
    async for event in events(service,job_id):
        yield 'data: '+json.dumps(event,ensure_ascii=False)+'\n\n' if event is not None else ': heartbeat\n\n'


async def wait(service,job_id):
    async for event in events(service,job_id):
        if event is not None and event['type']=='done':
            return {k:v for k,v in event.items() if k!='type'}
        if event is not None and event['type']=='error':
            raise github.UpdateError(event['code'],event['message'])
