"""python -m app.data_sync status|check|run|worker, using the app's configured paths."""
import argparse
import asyncio
import json

from app.data_sync.service import Service, configured_paths
from app.data_sync.store import DATASETS


async def main():
    parser = argparse.ArgumentParser(description='铁路数据持久更新任务')
    parser.add_argument('command', choices=('status', 'check', 'run', 'worker'))
    parser.add_argument('dataset', nargs='?', choices=(*DATASETS, 'all'), default='all')
    parser.add_argument('--once', action='store_true', help='处理当前到期任务后退出')
    args = parser.parse_args()
    from app.config import get_settings
    settings = get_settings()
    target, state = configured_paths()
    service = Service(target, state, interval_s=settings.data_update_interval_s)
    automatic = tuple(n.strip() for n in settings.data_auto_update_datasets.split(',') if n.strip())
    if any(n not in DATASETS for n in automatic):
        parser.error('DATA_AUTO_UPDATE_DATASETS 包含未知数据集')
    if args.command == 'status':
        print(json.dumps(service.status(), ensure_ascii=False, indent=2))
        return 0
    if args.command in ('run', 'check'):
        selected = automatic if args.dataset == 'all' else (args.dataset,)
        requested = [service.store.enqueue(n, 'check' if args.command == 'check' else 'apply')['id'] for n in selected]
    else:
        requested = []
        for name in automatic:
            service.store.enqueue(name, due_only=True)
        if not args.once:
            try:
                await service.serve(automatic)
            finally:
                from app.tools._http import aclose_client
                await aclose_client()
            return 0
    try:
        while await service.run_one(job_ids=requested if args.command in ('check','run') else None) is not None:
            pass
    finally:
        from app.tools._http import aclose_client
        await aclose_client()
    print(json.dumps(service.status(), ensure_ascii=False, indent=2))
    jobs=[service.store.job(i) for i in requested] if requested else service.store.status()['jobs']
    return 0 if all(j['state']=='succeeded' for j in jobs) else 1


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
