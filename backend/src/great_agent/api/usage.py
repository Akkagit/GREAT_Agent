"""Administrator-only statistics. Desktop members may submit only their own local counts."""
import asyncio
import csv
from datetime import date, datetime, timedelta, timezone
import io
import math
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, UUID4

router = APIRouter(tags=['usage'])
LOCAL = timezone(timedelta(hours=8))
SOURCES = {'desktop': '桌面版', 'web': '网页版'}

# No content fields, user identity, remote provider or client-selected module.
Count = Annotated[int, Field(strict=True, ge=0, le=100_000_000)]
Millis = Annotated[int, Field(strict=True, ge=0, le=86_400_000)]


class LocalCall(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: UUID4
    started: AwareDatetime
    model: str = Field(min_length=1, max_length=200, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$')
    status: Literal['succeeded', 'truncated', 'cancelled', 'timeout', 'failed']
    input_tokens: Count | None
    output_tokens: Count | None
    first_ms: Millis | None
    elapsed_ms: Millis


@router.post('/api/v1/usage/desktop/research')
@router.post('/api/v1/usage/desktop')
async def record_local_call(request: Request, call: LocalCall):
    state = request.state
    if (not request.app.state.settings.web_auth_enabled
            or not getattr(state, 'web_auth_user_id', None)
            or not getattr(state, 'web_auth_username', '')
            or request.headers.getlist('x-great-client') != ['desktop']):
        raise HTTPException(403, '请登录桌面版。')
    if call.first_ms is not None and call.first_ms > call.elapsed_ms:
        raise HTTPException(422, '首字耗时超过总耗时。')
    await asyncio.to_thread(request.app.state.usage_store.record_local,
                            state.web_auth_user_id, state.web_auth_username, call,
                            'research' if request.url.path.endswith('/research') else 'knowledge')
    return {'ok': True}


def administrator(request: Request):
    if not request.app.state.settings.web_auth_enabled or getattr(request.state, 'web_auth_role', '') != 'admin':
        raise HTTPException(403, '仅管理员可访问管理看板。')
    return request.app.state.usage_store


def summary(rows):
    def total(key):
        values = [r[key] for r in rows if r[key] is not None]
        return sum(values) if values else None
    def percentile(key, p):
        values = sorted(r[key] for r in rows if r[key] is not None)
        return values[max(0, math.ceil(len(values)*p)-1)] if values else None
    measured = [r for r in rows if r['input_tokens'] is not None and r['cached_tokens'] is not None]
    denominator = sum(r['input_tokens'] for r in measured)
    finished = [r for r in rows if r['status'] not in {'running','historical','unknown'}]
    return {'requests':len(rows), 'input_tokens':total('input_tokens'), 'output_tokens':total('output_tokens'),
            'usage_known':sum(r['input_tokens'] is not None and r['output_tokens'] is not None for r in rows),
            'cache_ratio':sum(r['cached_tokens'] for r in measured)/denominator if denominator else None,
            'p95_ms':percentile('elapsed_ms',.95), 'p95_first_ms':percentile('first_ms',.95),
            'avg_first_ms':sum(r['first_ms'] for r in rows if r['first_ms'] is not None)/sum(r['first_ms'] is not None for r in rows) if any(r['first_ms'] is not None for r in rows) else None,
            'success_rate':sum(r['status']=='succeeded' for r in finished)/len(finished) if finished else None}


@router.get('/api/v1/admin/usage')
async def overview(request:Request, start:date|None=None, end:date|None=None,
                   module:str=Query('',max_length=30), account:str=Query('',max_length=100),
                   model:str=Query('',max_length=200), skill:str=Query('',max_length=100),
                   page:int=Query(1,ge=1), size:int=Query(20,ge=1,le=100),
                   interval:str=Query('day',pattern='^(day|hour)$'), export:bool=False,
                   store=Depends(administrator)):
    end = end or datetime.now(LOCAL).date()
    start = start or end-timedelta(days=6)
    if start>end or (end-start).days>366:
        raise HTTPException(422,'请选择不超过367天的日期范围。')
    low = datetime.combine(start,datetime.min.time(),LOCAL).astimezone(timezone.utc).isoformat()
    high = datetime.combine(end+timedelta(days=1),datetime.min.time(),LOCAL).astimezone(timezone.utc).isoformat()
    rows = await asyncio.to_thread(store.rows, low, high, module, account, model, skill)
    if export:
        stream = io.StringIO(); writer = csv.writer(stream)
        writer.writerow(['时间','账号','来源','模块','模型','技能','输入tokens','输出tokens','缓存tokens','首字ms','总耗时ms','请求状态','轮次ID'])
        def safe(value):
            text = '未知' if value is None else str(value)
            return "'"+text if text.startswith(('=','+','-','@','\t','\r')) else text
        for r in rows:
            writer.writerow([safe(v) for v in [r['started'],r['account'],SOURCES.get(r.get('source'),'未知'),r['module'],r['model'],
                ','.join(s['name'] for s in r['skills']),r['input_tokens'],r['output_tokens'],r['cached_tokens'],r['first_ms'],r['elapsed_ms'],r['status'],r['run_id']]])
        return Response('\ufeff'+stream.getvalue(), media_type='text/csv',headers={'Content-Disposition':'attachment; filename="model-usage.csv"','Cache-Control':'no-store'})
    buckets = {}
    for r in rows:
        key = (r['started'] if isinstance(r['started'],datetime) else datetime.fromisoformat(r['started'])).astimezone(LOCAL).strftime('%Y-%m-%d' if interval=='day' else '%Y-%m-%d %H:00')
        buckets.setdefault(key,[]).append(r)
    grouped = {}
    for field in ('account','model'):
        values = {}
        for r in rows: values.setdefault(r[field] or '未知',[]).append(r)
        grouped[field] = [{'name':key,**summary(value)} for key,value in values.items()]
    choices = await asyncio.to_thread(store.rows, low, high)
    # Missing buckets are zero calls with unknown usage, never invented measurements.
    cursor = datetime.combine(start,datetime.min.time(),LOCAL)
    while cursor.date()<=end:
        key=cursor.strftime('%Y-%m-%d' if interval=='day' else '%Y-%m-%d %H:00')
        buckets.setdefault(key,[])
        cursor += timedelta(days=1) if interval=='day' else timedelta(hours=1)
    return {'summary':summary(rows), 'trend':[{'date':key,**summary(value)} for key,value in sorted(buckets.items())],
            'groups':grouped,'items':rows[(page-1)*size:page*size], 'total':len(rows),
            'options':{'accounts':sorted({r['account'] for r in choices if r['account']}),
                       'models':sorted({r['model'] for r in choices if r['model']}),
                       'skills':list({s['id']:s for r in choices for s in r['skills']}.values())}}
