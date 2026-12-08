"""Shared OCR handoff: device text or bounded desktop-local image recognition."""
from __future__ import annotations

import base64
import binascii
import threading
from typing import Literal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, StrictStr, root_validator
from app.ocr_extract import execute, ui_context

router=APIRouter(prefix='/ocr',tags=['ocr'])
OCR_SLOTS=threading.BoundedSemaphore(2)


class OCRRequest(BaseModel):
    text: StrictStr | None = Field(None,min_length=1,max_length=60000)
    image_base64: StrictStr | None = Field(None,min_length=1,max_length=11184812,repr=False)
    mime: Literal['image/png','image/jpeg','image/webp','image/gif']='image/png'

    class Config:
        extra='forbid'

    @root_validator
    def one_input(cls, values):
        if (values.get('text') is not None) == (values.get('image_base64') is not None):
            raise ValueError('请提供识别文字或一张图片')
        return values


@router.post('/extract')
async def ocr_extract(body: OCRRequest):
    text=body.text
    if text is None:
        from app.agent_images import image_info, local_ocr, LocalOCRUnavailable
        from app.updates.dictionary import run_io
        if not OCR_SLOTS.acquire(blocking=False):
            raise HTTPException(429, 'OCR 识别任务繁忙，请稍后重试')
        try:
            content=base64.b64decode(body.image_base64,validate=True)
            extension={'image/png':'.png','image/jpeg':'.jpg','image/webp':'.webp','image/gif':'.gif'}[body.mime]
            image_info(content,extension)
            text=await run_io(local_ocr,content,body.mime)
        except LocalOCRUnavailable:
            return {'status':'error','needs_local_ocr':True,'summary':'请先使用设备端OCR识别，再提交识别文字。','sources':[],'cards':[], 'observation':{}}
        except (ValueError,binascii.Error):
            raise HTTPException(422,'图片格式、大小或识别文字无效') from None
        finally:
            OCR_SLOTS.release()
    try:
        result = await execute('ocr_extract',{'text':text})
        result['ui_context'] = ui_context(result['cards'][0])
        return result
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
