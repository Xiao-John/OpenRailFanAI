"""Dictionary checks and explicit local refresh, independent of software releases."""
import asyncio
import ipaddress
from pathlib import Path
import tempfile
from urllib.parse import urlparse
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, constr, StrictBool
from app.api.local import local_mutation
from app.data import dict as data
from app.updates import data_pack, dictionary, github

router=APIRouter(prefix='/updates/dictionary',tags=['dictionary-updates'])


def failure(error):
    return HTTPException(409 if error.code=='busy' else 502,detail={'code':error.code,'message':error.message})


@router.get('/local')
def current():
    try:return {'component':'dictionary','status':'ok','current':dictionary.local(data.db_path())}
    except github.UpdateError as error:raise failure(error)


@router.get('')
async def check():
    try:return await dictionary.check(data.db_path())
    except github.UpdateError as error:raise failure(error)


class ApplyRequest(BaseModel):
    latest_version: constr(regex=r'^gtfs-\d{8}-\d{6}$')


@router.post('/apply')
async def apply(body: ApplyRequest,request: Request):
    local_mutation(request)
    try:
        info=await dictionary.check(data.db_path())
        if info['latest_version']!=body.latest_version:
            raise HTTPException(409,detail={'code':'release_changed','message':'词典版本已变化，请重新检查'})
        if not info['update_available']:return {'component':'dictionary','status':'unchanged','current':info['current']}
        durable=getattr(request.app.state,'data_sync',None)
        if durable is not None:
            from app.data_sync.progress import wait
            from functools import partial
            job=await dictionary.run_io(partial(durable.store.enqueue,'gtfs','apply',expected_version=body.latest_version))
            return await wait(durable,job['id'])
        with tempfile.TemporaryDirectory(prefix='railfan-dictionary-') as folder:
            archive=await asyncio.wait_for(github.download(info['asset'],Path(folder)),timeout=180)
            snapshot=Path(folder)/'snapshot.db'
            await dictionary.run_io(dictionary.build_feed,archive,snapshot,body.latest_version)
            result=await dictionary.run_io(dictionary.merge,snapshot,data.db_path())
        return {'component':'dictionary',**result}
    except asyncio.TimeoutError:raise HTTPException(504,detail={'code':'timeout','message':'词典下载超时'})
    except github.UpdateError as error:raise failure(error)


@router.post('/apply/stream')
async def apply_stream(body: ApplyRequest,request: Request):
    local_mutation(request)
    from fastapi.responses import StreamingResponse
    durable=getattr(request.app.state,'data_sync',None)
    if durable is not None:
        try:
            info=await dictionary.check(data.db_path())
            if info['latest_version']!=body.latest_version:
                raise HTTPException(409,detail={'code':'release_changed','message':'词典版本已变化，请重新检查'})
            from app.data_sync.progress import stream
            from functools import partial
            job=await dictionary.run_io(partial(durable.store.enqueue,'gtfs','apply',expected_version=body.latest_version))
        except github.UpdateError as error:
            raise failure(error)
        return StreamingResponse(stream(durable,job['id']),media_type='text/event-stream',
                                 headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})
    from app.updates.dictionary_progress import stream
    return StreamingResponse(stream(body.latest_version,data.db_path()),media_type='text/event-stream',
                             headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})


class RailCodeApply(BaseModel):
    confirmed: StrictBool = False
    snapshot: dict
    published_at: str

    class Config:
        extra='forbid'


@router.get('/rail-code')
def rail_code_status():
    from app.rail_code.lookup import status
    return status()


@router.post('/rail-code/apply')
async def apply_rail_code(body: RailCodeApply, request: Request):
    local_mutation(request)
    if body.confirmed is not True:
        raise HTTPException(422,'请明确确认更新新旧车次对照')
    from app.rail_code.dictionary import install
    try:
        return await dictionary.run_io(install,body.snapshot,body.published_at)
    except (ValueError,TypeError,KeyError):
        raise HTTPException(422,'新旧号快照格式、版本或内容无效') from None


class DataPackApplyRequest(BaseModel):
    latest_version: constr(regex=r'^data-\d{8}(?:-\d{1,6})?$')


@router.get('/pack/local')
def data_pack_local():
    try:
        return {'component': 'data_pack', 'status': 'ok', 'current': data_pack.local(data.db_path())}
    except github.UpdateError as error:
        raise failure(error)


@router.get('/pack')
async def data_pack_check():
    try:
        return await data_pack.check(data.db_path())
    except github.UpdateError as error:
        raise failure(error)


@router.post('/pack/apply')
async def data_pack_apply(body: DataPackApplyRequest, request: Request):
    local_mutation(request)
    try:
        info = await data_pack.check(data.db_path())
        if info.get('latest_version') != body.latest_version or not info.get('asset'):
            raise HTTPException(409, detail={'code': 'release_changed', 'message': '数据包版本已变化，请重新检查'})
        if not info.get('update_available'):
            return {'component': 'data_pack', 'status': 'unchanged', 'current': info['current']}
        durable=getattr(request.app.state,'data_sync',None)
        if durable is not None:
            from app.data_sync.progress import wait
            from functools import partial
            job=await dictionary.run_io(partial(durable.store.enqueue,'pack','apply',expected_version=body.latest_version))
            return await wait(durable,job['id'])
        with tempfile.TemporaryDirectory(prefix='railfan-datapack-') as folder:
            archive = await asyncio.wait_for(github.download(info['asset'], Path(folder)), timeout=240)
            result = await dictionary.run_io(data_pack.install_pack, archive, data.db_path(), body.latest_version)
        return {'component': 'data_pack', **result}
    except asyncio.TimeoutError:
        raise HTTPException(504, detail={'code': 'timeout', 'message': '数据包下载超时'})
    except github.UpdateError as error:
        raise failure(error)


@router.post('/pack/apply/stream')
async def data_pack_apply_stream(body: DataPackApplyRequest, request: Request):
    local_mutation(request)
    from fastapi.responses import StreamingResponse
    durable = getattr(request.app.state, 'data_sync', None)
    try:
        info = await data_pack.check(data.db_path())
        if info.get('latest_version') != body.latest_version or not info.get('asset'):
            raise HTTPException(409, detail={'code': 'release_changed', 'message': '数据包版本已变化，请重新检查'})
        if durable is not None:
            from app.data_sync.progress import stream
            from functools import partial
            job = await dictionary.run_io(partial(durable.store.enqueue, 'pack', 'apply', expected_version=body.latest_version))
            return StreamingResponse(
                stream(durable, job['id']),
                media_type='text/event-stream',
                headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
            )
    except github.UpdateError as error:
        raise failure(error)

    async def fallback_events():
        import json as _json
        yield f"data: {_json.dumps({'type': 'progress', 'stage': 'download'}, ensure_ascii=False)}\n\n"
        try:
            with tempfile.TemporaryDirectory(prefix='railfan-datapack-') as folder:
                archive = await asyncio.wait_for(github.download(info['asset'], Path(folder)), timeout=240)
                yield f"data: {_json.dumps({'type': 'progress', 'stage': 'import'}, ensure_ascii=False)}\n\n"
                result = await dictionary.run_io(data_pack.install_pack, archive, data.db_path(), body.latest_version)
            yield f"data: {_json.dumps({'type': 'done', 'component': 'data_pack', **result}, ensure_ascii=False)}\n\n"
        except asyncio.TimeoutError:
            yield f"data: {_json.dumps({'type': 'error', 'code': 'timeout', 'message': '数据包下载超时'}, ensure_ascii=False)}\n\n"
        except github.UpdateError as error:
            yield f"data: {_json.dumps({'type': 'error', 'code': error.code, 'message': error.message}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        fallback_events(),
        media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )
