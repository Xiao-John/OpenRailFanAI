"""Public GitHub release metadata and bounded, checksum-verified downloads."""
from __future__ import annotations

import copy
import hashlib
import inspect
from pathlib import Path
import re
import tempfile
from urllib.parse import urlparse

import httpx

APP_REPO = 'Xiao-John/OpenRailFanAI'
RFA_REPO = 'Xiao-John/RailFanAI'
DICT_REPO = 'wensimehrp/chinese-railway-gtfs'
CDN_HOST = 'd3ozxrdoeaixxv.cloudfront.net'
CF_PAGES_HOST = 'railfanai.pages.dev'
CDN_REPO_SLUGS = {
    APP_REPO: 'openrailfanai',
    RFA_REPO: 'railfanai',
    DICT_REPO: 'chinese-railway-gtfs',
}
HEADERS = {'User-Agent':'OpenRailFanAI-updater','Accept':'application/vnd.github+json',
           'X-GitHub-Api-Version':'2022-11-28'}
MAX_METADATA = 2 * 1024 * 1024
_ETAG_CACHE: dict[tuple[str, str], tuple[str, object]] = {}
_ETAG_CACHE_MAX = 64


def clear_metadata_cache() -> None:
    _ETAG_CACHE.clear()


class UpdateError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


def limited(response):
    """Preserve upstream backoff for metadata and asset requests."""
    if response.status_code not in (403,429):
        return
    import time
    from email.utils import parsedate_to_datetime
    error=UpdateError('rate_limited','GitHub访问受限，请稍后重试')
    raw=response.headers.get('Retry-After','')
    delay=None
    if raw.isdigit():
        delay=int(raw)
    elif raw:
        try:delay=parsedate_to_datetime(raw).timestamp()-time.time()
        except (ValueError,TypeError,OverflowError):pass
    reset=response.headers.get('X-RateLimit-Reset','')
    if delay is None and reset.isdigit():delay=int(reset)-time.time()
    error.retry_after=max(1,min(86400,delay)) if delay is not None else None
    raise error


def cdn_host() -> str:
    import os
    return (os.environ.get('ORFA_CDN_HOST') or CDN_HOST).strip().lower()


def cdn_hosts() -> tuple[str, ...]:
    import os
    raw = os.environ.get('ORFA_CDN_HOSTS')
    if raw is not None:
        return tuple(h.strip().lower() for h in raw.split(',') if h.strip())
    primary = cdn_host()
    hosts = [primary] if primary else []
    if CF_PAGES_HOST and CF_PAGES_HOST not in hosts:
        hosts.append(CF_PAGES_HOST)
    return tuple(hosts)


def validate_url(url: str, *, asset=False) -> None:
    parsed = urlparse(url)
    cdns = set(cdn_hosts())
    hosts = ({'github.com','release-assets.githubusercontent.com','objects.githubusercontent.com'} | cdns) if asset else ({'api.github.com'} | cdns)
    if (parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username or parsed.password
            or parsed.port not in (None,443)):
        raise UpdateError('unsafe_url','更新地址不属于允许的更新服务')


def _cdn_metadata_urls(repo: str, endpoint: str) -> list[str]:
    slug = CDN_REPO_SLUGS.get(repo)
    if not slug:
        return []
    suffix = None
    if endpoint == 'releases/latest':
        suffix = f'/releases/{slug}/latest.json'
    elif endpoint.startswith('releases') and '&page=' not in endpoint and '?page=' not in endpoint:
        suffix = f'/releases/{slug}/releases.json'
    if not suffix:
        return []
    return [f'https://{host}{suffix}' for host in cdn_hosts()]


async def _fetch_json(url: str, cache_key: tuple[str, str], *, headers: dict[str, str]):
    cached = _ETAG_CACHE.get(cache_key)
    req_headers = dict(headers)
    if cached is not None:
        req_headers['If-None-Match'] = cached[0]
    async with httpx.AsyncClient(timeout=20,trust_env=False,follow_redirects=False) as client:
        async with client.stream('GET',url,headers=req_headers) as response:
            if response.status_code == 304 and cached is not None:
                return copy.deepcopy(cached[1])
            if response.status_code == 404:raise UpdateError('not_published','尚无可用的正式更新')
            limited(response)
            response.raise_for_status()
            etag = response.headers.get('ETag') or response.headers.get('etag')
            body=bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body)>MAX_METADATA:raise UpdateError('metadata_size','更新信息超过允许大小')
    import json
    parsed = json.loads(body)
    if etag:
        if len(_ETAG_CACHE) >= _ETAG_CACHE_MAX and cache_key not in _ETAG_CACHE:
            _ETAG_CACHE.pop(next(iter(_ETAG_CACHE)))
        _ETAG_CACHE[cache_key] = (etag, copy.deepcopy(parsed))
    return parsed


async def metadata(repo: str, endpoint='releases/latest', *, accepts=None):
    if repo not in (APP_REPO,RFA_REPO,DICT_REPO):raise UpdateError('repository','未知更新仓库')
    # 1. Try CloudFront CDN -> Cloudflare Pages mirrors first, then fall back to GitHub API.
    expect_list = endpoint.startswith('releases') and endpoint != 'releases/latest'
    for cdn_url in _cdn_metadata_urls(repo, endpoint):
        try:
            parsed = await _fetch_json(
                cdn_url, ('cdn', cdn_url),
                headers={'User-Agent': HEADERS['User-Agent'], 'Accept': 'application/json'},
            )
            if (expect_list and isinstance(parsed, list)) or (not expect_list and isinstance(parsed, dict)):
                # A mirror may only contain the latest few mixed app/data releases.
                if accepts is None or accepts(parsed):
                    return parsed
        except Exception:
            continue

    url = f'https://api.github.com/repos/{repo}/{endpoint}'
    try:
        return await _fetch_json(url, (repo, endpoint), headers=HEADERS)
    except UpdateError:raise
    except (httpx.HTTPError,ValueError,TypeError):raise UpdateError('network','无法读取GitHub更新信息') from None


def asset_info(raw: dict, repo: str, tag: str, limit: int) -> dict:
    name=raw.get('name','');digest=raw.get('digest') or ''
    if not re.fullmatch(r'[A-Za-z0-9_.-]+',name):raise UpdateError('asset','更新文件名无效')
    if not re.fullmatch(r'sha256:[0-9a-fA-F]{64}',digest):raise UpdateError('checksum_missing','发布文件缺少SHA-256校验信息')
    size=raw.get('size');aid=raw.get('id');url=raw.get('browser_download_url','')
    if type(size) is not int or not 0<size<=limit or type(aid) is not int or aid<=0:
        raise UpdateError('asset','发布文件大小或标识无效')
    validate_url(url,asset=True)
    if urlparse(url).netloc!='github.com' or urlparse(url).path!=f'/{repo}/releases/download/{tag}/{name}':
        raise UpdateError('asset','下载文件不属于目标发布版本')
    urls: list[str] = []
    slug = CDN_REPO_SLUGS.get(repo)
    if slug:
        for host in cdn_hosts():
            urls.append(f'https://{host}/releases/{slug}/{tag}/{name}')
    urls.append(url)
    return {'id':aid,'name':name,'size':size,'sha256':digest[7:].lower(),'url':url,'urls':urls}


async def download(asset: dict, directory: Path, *, progress=None) -> Path:
    import asyncio
    import os

    async def report(stage, completed):
        # Durable clients checkpoint in a worker thread. The legacy queue
        # accepts the same event synchronously.
        value = progress({'stage':stage,'completed':completed,'total':asset['size'],'unit':'bytes'})
        if inspect.isawaitable(value):
            await value

    directory.mkdir(parents=True,exist_ok=True)
    fd,path=tempfile.mkstemp(prefix='.update-',suffix='.part',dir=directory)
    os.close(fd);target=Path(path)

    candidates = [u for u in (asset.get('urls') or [asset['url']]) if isinstance(u, str) and u]
    if not candidates:
        candidates = [asset['url']]

    last_error: UpdateError | None = None
    try:
        for idx, initial_url in enumerate(candidates):
            url = initial_url
            count = 0
            digest = hashlib.sha256()
            try:
                if progress:await report('download', 0)
                async with httpx.AsyncClient(timeout=httpx.Timeout(30,read=60),trust_env=False,follow_redirects=False) as client:
                    for _attempt in range(6):
                        validate_url(url,asset=True)
                        async with client.stream('GET',url,headers={'User-Agent':HEADERS['User-Agent'],'Accept-Encoding':'identity'}) as response:
                            if response.status_code in (301,302,303,307,308):
                                from urllib.parse import urljoin
                                url=urljoin(url,response.headers.get('location',''));continue
                            limited(response)
                            response.raise_for_status()
                            with target.open('wb') as file:
                                async for chunk in response.aiter_bytes():
                                    count+=len(chunk)
                                    if count>asset['size']:raise UpdateError('size','下载文件超过声明大小')
                                    digest.update(chunk);file.write(chunk)
                                    if progress:await report('download', count)
                            break
                    else:raise UpdateError('redirect','下载重定向过多')
                if progress:await report('verify', count)
                if count!=asset['size'] or digest.hexdigest()!=asset['sha256']:
                    raise UpdateError('checksum','下载文件大小或SHA-256不匹配')
                return target
            except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
                raise
            except UpdateError as err:
                last_error = err
                if idx + 1 < len(candidates):
                    continue
                raise
            except BaseException:
                last_error = UpdateError('download','更新下载失败，请重试')
                if idx + 1 < len(candidates):
                    continue
                raise last_error from None
        raise last_error or UpdateError('download','更新下载失败，请重试')
    except BaseException:
        target.unlink(missing_ok=True)
        raise
