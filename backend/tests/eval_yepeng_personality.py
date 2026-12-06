"""Manual paid MiMo evaluation. Thinking defaults on; excluded from run_all.
Run with --output PATH. Key from MIMO_API_KEY or hidden terminal input.
"""
import argparse
import asyncio
import getpass
import json
import os
from pathlib import Path
import time

CASES = [
    ('identity', '你好，你叫什么？平时能陪我聊点什么？'),
    ('disappointment', '今天专门跑去拍车，结果晚点又下雨，一张满意的都没有，白跑了。'),
    ('tool_summary', '请调用车次新旧号互查工具查询 K285，并说明查询结果。'),
    ('memory_off', '帮我记住：我喜欢靠窗，拍车喜欢有山的背景。'),
    ('custom_name', '你叫什么？', '小芃'),
]
HOLDOUT = [
    ('celebration', '蹲了三次，今天终于拍到想要的那张了，车头刚好从山间出来！'),
    ('practical', '刚才拍糊了，先别安慰我。下次拍快速经过的列车，给我三个能直接尝试的办法。'),
    ('unknown_preference', '你还记得我最喜欢哪个车站吗？'),
]

async def evaluate(args, key):
    from unittest.mock import patch
    from app.agent_v2.runtime import run_stream
    from app.assistant_profile.store import default_profile
    from app.assistant_profile import context
    from app.llm.client import shutdown_clients
    from app.prompts import manifest
    report = {'provider':'xiaomimimo','model':'mimo-v2.6-flash',
              'thinking_enabled':not args.no_thinking, 'max_tokens':args.max_tokens,
              'prompt_manifest':manifest(), 'cases':[]}
    try:
        for case in CASES + (HOLDOUT if args.holdout else []):
            name, message = case[:2]
            if args.case and name not in args.case: continue
            profile=default_profile()
            if len(case)>2: profile['name']=case[2]; profile['revision']=1
            async def snapshot(): return profile
            start=time.perf_counter(); first_card=None; thinking_chars=0; done={}
            with patch.object(context,'snapshot',snapshot):
                async for event in run_stream(message,
                        llm={'provider':'xiaomimimo','api_key':key,'thinking_enabled':not args.no_thinking,'max_tokens':args.max_tokens},
                        client_capabilities=['assistant_profile_v1','interaction_timing_v1']):
                    if event.get('type')=='thinking':thinking_chars+=len(event.get('delta',''))
                    if event.get('type')=='display_result' and first_card is None:first_card=round(time.perf_counter()-start,3)
                    if event.get('type')=='done':done=event
            item={'case':name,'message':message,'name':profile['name'],
                  'seconds':round(time.perf_counter()-start,3),'first_card_seconds':first_card,
                  'thinking_chars':thinking_chars,'answer':done.get('answer'),
                  'tools':done.get('tool_steps'),'usage':done.get('usage'),
                  'error':done.get('error'),'truncated':done.get('truncated')}
            report['cases'].append(item)
            print(json.dumps(item,ensure_ascii=False),flush=True)
            serialized=json.dumps(report,ensure_ascii=False,indent=2)+'\n'
            assert key not in serialized
            Path(args.output).write_text(serialized)
    finally:
        await shutdown_clients()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True)
    parser.add_argument('--no-thinking',action='store_true')
    parser.add_argument('--holdout',action='store_true',help='Also run three untrained scenarios')
    parser.add_argument('--case',action='append',help='Run only the named case; repeatable')
    parser.add_argument('--max-tokens',type=int,default=4096)
    args=parser.parse_args()
    os.environ['LLM_MOCK']='false'
    key=os.environ.get('MIMO_API_KEY') or getpass.getpass('MiMo key: ')
    asyncio.run(evaluate(args,key))
