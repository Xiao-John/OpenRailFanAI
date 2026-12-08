"""Persistent data-job API; state is owned by the backend rather than the view."""
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.local import local_mutation
from app.updates.dictionary import run_io

router = APIRouter(prefix='/data', tags=['data-sync'])


def service(request):
    result = getattr(request.app.state, 'data_sync', None)
    if result is None:
        raise HTTPException(503, '数据更新服务尚未启动')
    return result


class CreateJob(BaseModel):
    dataset: Literal['gtfs', 'pack', 'stations', 'rail_code']
    mode: Literal['check', 'apply'] = 'apply'

    class Config:
        extra = 'forbid'


@router.get('/status')
async def status(request: Request):
    return await run_io(service(request).status)


@router.post('/jobs', status_code=202)
async def enqueue(body: CreateJob, request: Request):
    local_mutation(request)
    result=await run_io(service(request).store.enqueue, body.dataset, body.mode)
    result.pop('payload',None)
    return result


@router.get('/jobs/{job_id}')
async def job(job_id: str, request: Request):
    result = await run_io(service(request).store.job, job_id)
    if result is None:
        raise HTTPException(404, '数据更新任务不存在')
    # Internal download metadata and source payloads stay in the backend.
    result.pop('payload', None)
    return result


@router.get('/jobs/{job_id}/events')
async def job_events(job_id: str,request: Request):
    from fastapi.responses import StreamingResponse
    from app.data_sync.progress import stream
    worker=service(request)
    if await run_io(worker.store.job,job_id) is None:
        raise HTTPException(404,'数据更新任务不存在')
    return StreamingResponse(stream(worker,job_id),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})
