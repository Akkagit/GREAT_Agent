"""Per physical request ledger. No prompts, keys or response text are stored."""
from great_agent.pg import runtime as pg
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

context = ContextVar('model_usage_context', default=None)
observation = ContextVar('model_usage_observation', default=None)


@contextmanager
def usage_scope(**values):
    token = context.set({**(context.get() or {}), **values})
    try:
        yield
    finally:
        context.reset(token)


def observe(chunk):
    state = observation.get()
    if state is None:
        return
    if isinstance(chunk.get('usage'), dict):
        state['usage'] = chunk['usage']
    choices = chunk.get('choices')
    for choice in choices if isinstance(choices,list) else []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get('delta') or {}
        if not isinstance(delta, dict):
            continue
        if state.get('first_ms') is None and any(delta.get(k) for k in ('content', 'reasoning_content', 'reasoning')):
            state['first_ms'] = (time.monotonic() - state['clock']) * 1000
        if choice.get('finish_reason'):
            state['finish_reason'] = choice['finish_reason']


class UsageStore:
    def __init__(self, path):
        self.path = path if pg.postgres(path) else str(path)
        if pg.postgres(path):
            return
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            first_install = db.execute("SELECT 1 FROM sqlite_master WHERE name='model_usage_calls'").fetchone() is None
            db.execute('''CREATE TABLE IF NOT EXISTS model_usage_calls (
                id TEXT PRIMARY KEY, started TEXT NOT NULL, module TEXT NOT NULL,
                account TEXT, run_id TEXT, conversation_id TEXT, model TEXT, provider TEXT,
                skills TEXT NOT NULL, status TEXT NOT NULL, http_status INTEGER,
                input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER,
                first_ms REAL, elapsed_ms REAL, finish_reason TEXT, usage_json TEXT, source TEXT)''')
            # 老记录没有可验证的客户端信息。并发启动时加锁后重查，避免重复迁移。
            if not any(r['name'] == 'source' for r in db.execute('PRAGMA table_info(model_usage_calls)')):
                pg.lock(db)
                if not any(r['name'] == 'source' for r in db.execute('PRAGMA table_info(model_usage_calls)')):
                    db.execute('ALTER TABLE model_usage_calls ADD COLUMN source TEXT')
            db.execute('CREATE INDEX IF NOT EXISTS ix_model_usage_started ON model_usage_calls(started)')
            if first_install and db.execute("SELECT 1 FROM sqlite_master WHERE name='research_model_calls'").fetchone():
                # Import only once, before live capture starts, keyed by immutable
                # physical call IDs. Old accounts/first-token times remain unknown.
                for row in db.execute('''SELECT c.*,r.session_id,r.context_json,r.budget_json
                    FROM research_model_calls c JOIN research_runs r ON r.id=c.run_id''').fetchall():
                    try:
                        usage = json.loads(row['usage_json'] or '{}')
                        budget = json.loads(row['budget_json'] or '{}')
                        skills = json.loads(row['context_json']).get('skills', [])
                        model = budget.get('model_config',{}).get('name') or '未知'
                        prompt, output = usage.get('prompt_tokens'), usage.get('completion_tokens')
                        cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
                        valid = lambda n: n if type(n) is int and n>=0 else None
                        prompt, output, cached = valid(prompt), valid(output), valid(cached)
                        if cached is not None and (prompt is None or cached>prompt): cached=None
                        started = datetime.fromisoformat(row['created_at']).replace(tzinfo=timezone.utc).isoformat()
                        db.execute('''INSERT OR IGNORE INTO model_usage_calls
                            (id,started,module,run_id,conversation_id,model,skills,status,input_tokens,output_tokens,cached_tokens,usage_json)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''', ('legacy:'+row['id'],started,'research',row['run_id'],row['session_id'],model,
                            json.dumps([{k:s[k] for k in ('id','name','version_id')} for s in skills]),
                            'historical' if row['status']=='completed' else 'unknown',prompt,output,cached,json.dumps(usage)))
                    except (ValueError,TypeError,KeyError,AttributeError):
                        continue

    @contextmanager
    def db(self):
        if pg.postgres(self.path):
            with self.path.store() as db:
                yield db
            return
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def start(self, meta, payload, host):
        ident = uuid4().hex
        with self.db() as db:
            db.execute('''INSERT INTO model_usage_calls
                (id,started,module,account,run_id,conversation_id,model,provider,skills,status,source)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)''', (ident, datetime.now(timezone.utc).isoformat(),
                meta.get('module', 'workbench'), meta.get('account'), meta.get('run_id'), meta.get('conversation_id'),
                payload.get('model'), host, json.dumps(meta.get('skills', []), ensure_ascii=False),
                'running', meta.get('source')))
        return ident

    def record_local(self, user_id, username, call, module='knowledge'):
        """Only local Ollama calls take this path. A retry reuses its immutable ID."""
        with self.db() as db:
            db.execute('''INSERT INTO model_usage_calls
                (id,started,module,account,source,model,provider,skills,status,
                 input_tokens,output_tokens,first_ms,elapsed_ms)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING''',
                (f'ollama:{user_id}:{call.id.hex}', call.started.astimezone(timezone.utc).isoformat(),
                 module, username, 'desktop', call.model, 'Ollama', '[]', call.status,
                 call.input_tokens, call.output_tokens, call.first_ms, call.elapsed_ms))

    def finish(self, ident, state, status, http_status=None):
        usage = state.get('usage') or {}
        def number(value):
            return value if type(value) is int and value >= 0 else None
        prompt = number(usage.get('prompt_tokens', usage.get('input_tokens')))
        output = number(usage.get('completion_tokens', usage.get('output_tokens')))
        details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details') or {}
        cached = number(details.get('cached_tokens')) if isinstance(details, dict) else None
        if cached is None:
            cached = number(usage.get('prompt_cache_hit_tokens'))
        if cached is not None and (prompt is None or cached > prompt):
            cached = None
        with self.db() as db:
            db.execute('''UPDATE model_usage_calls SET status=?,http_status=?,input_tokens=?,output_tokens=?,
                cached_tokens=?,first_ms=?,elapsed_ms=?,finish_reason=?,usage_json=? WHERE id=?''',
                (status,http_status,prompt,output,cached,state.get('first_ms'),
                 (time.monotonic()-state['clock'])*1000,state.get('finish_reason'),
                 json.dumps(usage) if usage else None,ident))

    def rows(self, start, end, module='', account='', model='', skill=''):
        sql = 'SELECT * FROM model_usage_calls WHERE started>=? AND started<?'
        args = [start, end]
        if pg.postgres(self.path):
            args = [datetime.fromisoformat(v) if isinstance(v,str) else v for v in args]
        for key, value in [('module',module),('account',account),('model',model)]:
            if value:
                sql += f' AND {key}=?'; args.append(value)
        if skill:
            sql += (" AND EXISTS (SELECT FROM jsonb_array_elements(skills::jsonb) val WHERE val->>'id'=?)"
                    if pg.postgres(self.path) else
                    " AND EXISTS (SELECT 1 FROM json_each(model_usage_calls.skills) WHERE json_extract(value,'$.id')=?)")
            args.append(skill)
        with self.db() as db:
            rows = [dict(r) for r in db.execute(sql+' ORDER BY started DESC,id', args)]
        for row in rows:
            row['skills'] = json.loads(row['skills'])
            row.pop('usage_json', None)
        return rows


async def tracked_send(client, request, sender):
    meta = context.get()
    if not meta or not meta.get('store'):
        return await sender(client, request)
    store = meta['store']
    payload = json.loads(request.content)
    ident = store.start(meta, payload, request.url.host)
    state = {'clock':time.monotonic(), 'first_ms':None}
    token = observation.set(state)
    status, code = 'failed', None
    try:
        response = await sender(client, request)
        code = response.status_code
        await response.aread()
        if response.is_success:
            try:
                body = response.json()
                if isinstance(body.get('usage'), dict): state['usage'] = body['usage']
                state['finish_reason'] = body.get('choices', [{}])[0].get('finish_reason')
                status = 'truncated' if state.get('finish_reason') == 'length' else 'succeeded'
            except (ValueError, KeyError, IndexError, AttributeError, TypeError):
                status = 'failed'
        return response
    except BaseException as error:
        status = 'cancelled' if type(error).__name__ == 'CancelledError' else 'timeout' if 'Timeout' in type(error).__name__ else 'failed'
        raise
    finally:
        observation.reset(token)
        store.finish(ident, state, status, code)


async def monitored_post(client, url, **kwargs):
    async def plain_send(client, request):
        return await client.send(request, stream=True)
    return await tracked_send(client, client.build_request('POST',url,**kwargs), plain_send)


class UsageMiddleware:
    def __init__(self, app, store):
        self.app, self.store = app, store

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        state, path = scope.get('state', {}), scope['path']
        module = 'knowledge' if '/knowledge/' in path else 'research' if '/research/' in path else 'workbench'
        parts = path.split('/')
        conversation = next((parts[i+1] for i,x in enumerate(parts[:-1]) if x in ('conversations','sessions')), None)
        # 客户端标记只用于统计。身份与权限始终由登录会话提供。
        tags = [v for k, v in scope.get('headers', ()) if k.lower() == b'x-great-client']
        source = 'desktop' if tags == [b'desktop'] else 'web' if not tags or tags == [b'web'] else None
        with usage_scope(store=self.store, module=module, source=source, account=state.get('web_auth_username') or None,
                         conversation_id=conversation):
            await self.app(scope, receive, send)
