"""Read back the service's active train numbering compatibility phase."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StrictBool

from app.fuck_cr import Mode, selected_mode

router = APIRouter(prefix='/fuck-cr', tags=['fuck-cr'])


class CompatibilityStatus(BaseModel):
    schema_version: Literal[1] = 1
    feature: Literal['fuck_cr'] = 'fuck_cr'
    button_label: str = '一键FUCK_CR'
    mode: Literal['legacy', 'shadow', 'phase1']
    enabled: bool = False
    new_rules_ready: bool = False
    can_enable: bool = False
    message: str = '新版车次兼容规则尚未就绪。'


class ActivationRequest(BaseModel):
    enabled: StrictBool

    class Config:
        extra = 'forbid'


class ActivationResult(BaseModel):
    requested_enabled: bool
    changed: bool = False
    status: CompatibilityStatus


def compatibility_status() -> CompatibilityStatus:
    # Keep readiness closed until actual business routing and provider checks
    # exist. A parser, environment flag or frontend preference is not readiness.
    mode = selected_mode()
    if mode is Mode.PHASE1:
        return CompatibilityStatus(mode=mode.value, enabled=True, new_rules_ready=True,
                                   message='第一阶段普速兼容已启用，旧号对照限已核实条目。')
    return CompatibilityStatus(mode=mode.value)


@router.get('/status', response_model=CompatibilityStatus)
async def status():
    return compatibility_status()


@router.post('/activation', response_model=ActivationResult)
async def activation(request: ActivationRequest):
    current = compatibility_status()
    if current.enabled and not request.enabled:
        raise HTTPException(status_code=409, detail={
            'code': 'fuck_cr_managed_by_server',
            'message': '请使用服务端配置切换第一阶段兼容状态。',
            'status': current.dict(),
        })
    if request.enabled and not current.enabled:
        raise HTTPException(status_code=409, detail={
            'code': 'fuck_cr_not_ready',
            'message': current.message,
            'status': current.dict(),
        })
    return ActivationResult(requested_enabled=request.enabled, status=current)
