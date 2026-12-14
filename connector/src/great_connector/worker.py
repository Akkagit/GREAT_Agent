"""Device work loop: scoped jobs, leases, cancellation and idempotent delivery."""
from __future__ import annotations
import asyncio
import hashlib
import json
from pathlib import Path
import random
import sys
import time
from uuid import UUID, uuid4
from . import __version__
from .api import APIError
from .mcp_runtime import Supervisor, MCPError
from .state import check_path, private_directory, digest, StateError
from great_connector_contracts import ZOTERO, catalog_digest

ZOTERO_TOOLS = frozenset(ZOTERO.tools)


def builtin_command():
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--mcp-zotero']
    # Fixed repository entry for development; no server-supplied paths or code.
    source = Path(__file__).resolve().parents[3] / 'backend/src'
    return [sys.executable, '-I', '-c',
            'import runpy,sys;sys.path.insert(0,' + repr(str(source)) + ");runpy.run_module('great_agent.connectors.providers',run_name='__main__')"]


def service_scope(service):
    return service.get('scope', service.get('config', {}).get('scope', {}))


class DeviceWorker:
    def __init__(self, api, store, *, command=None, notify=lambda event: None):
        self.api, self.store = api, store
        self.command = command or builtin_command()
        self.notify = notify
        self.supervisor = Supervisor()
        self.services = {}
        self.active = {}
        self.stopping = asyncio.Event()
        self.slots = asyncio.Semaphore(2)
        self.health = {}
        self.suspended = False
        self.accepting = asyncio.Event()
        self.accepting.set()
        self.claiming = False
        self.work_changed = asyncio.Event()
        self.control_ready = asyncio.Event()
        self.control_ready.set()
        self.boot_id = str(uuid4())
        self._journal = None

    @property
    def journal(self):
        if self._journal is None:
            from .journal import ExecutionJournal
            self._journal = ExecutionJournal(self.store)
        return self._journal

    def resume(self):
        self.accepting.set()
        self.work_changed.set()

    async def quiesce(self, timeout=180):
        """Stop new claims, drain existing leases without cancelling their work."""
        self.accepting.clear()
        try:
            async with asyncio.timeout(timeout):
                while True:
                    self.work_changed.clear()
                    if self.stopping.is_set():
                        self.resume()
                        return False
                    active = sum(not task.done() for task in self.active.values())
                    self.notify({'type': 'update_waiting', 'active_jobs': active})
                    # An already-issued long poll can still acquire a lease.
                    # Finish that work too before declaring the worker idle.
                    if not self.claiming and not active:
                        return True
                    await self.work_changed.wait()
        except TimeoutError:
            self.resume()
            return False
        except BaseException:
            self.resume()
            raise

    async def reconcile(self, response):
        device = response.get('device', response)
        if isinstance(device, dict) and device.get('status'):
            self.suspended = device['status'] != 'active'
            if self.suspended:
                self.control_ready.clear()
                for task in list(self.active.values()):
                    task.cancel()
                await self.supervisor.close()
            else:
                self.control_ready.set()
        if isinstance(device, dict) and device.get('name'):
            self.notify({'type': 'device', 'name': device.get('name', ''), 'account': device.get('owner', '')})
        services = response.get('services', [])
        if not self.suspended:
            for index, service in enumerate(services):
                grant = self.store.read('grant-' + service['id'])
                if not grant or grant['scope'] != service_scope(service) or not service.get('enabled', True):
                    continue
                receipt = service.get('local_approval_digest')
                if receipt == grant.get('local_approval_digest') and service['grant_revision'] >= grant['grant_revision']:
                    if grant.get('approval_state') == 'pending' or grant['grant_revision'] != service['grant_revision']:
                        self.store.write({**grant, 'grant_revision': service['grant_revision'], 'approval_state': 'accepted'}, 'grant-' + service['id'])
                elif grant.get('approval_state') == 'pending' and service['grant_revision'] <= grant['grant_revision']:
                    try:
                        services[index] = await self.deliver_approval(service['id'], grant)
                    except APIError as error:
                        self.notify({'type': 'status', 'status': error.code})
        self.services = {value['id']: value for value in services}
        for identifier, actor in list(self.supervisor.actors.items()):
            remote = self.services.get(identifier)
            grant = self.store.read('grant-' + identifier)
            changed = (not grant or actor.config.get('scope') != grant['scope'] or actor.config.get('roots') != grant['roots']
                       or actor.grant_revision != grant['grant_revision'] or (remote and remote['grant_revision'] != grant['grant_revision']))
            if changed or not remote or not remote.get('enabled', True) or remote.get('status') in ('revoked', 'disabled', 'pending_local'):
                await actor.close()
                self.supervisor.actors.pop(identifier, None)
        for job_id in response.get('cancelled_job_ids', []):
            if job_id in self.active:
                self.active[job_id].cancel()
        self.notify({'type': 'services', 'services': [
            {**service, 'health': 'crash_paused'} if getattr(self.supervisor.actors.get(service['id']), 'status', '') == 'crash_paused'
            else service for service in services]})

    async def heartbeat(self):
        while not self.stopping.is_set():
            try:
                result = await self.api.request('POST', '/work/heartbeat', body={'version': __version__, 'boot_id': self.boot_id, 'build_id': self.build_id(), 'services': [
                    {'id': key, 'provider_version': ZOTERO.version, 'policy_digest': ZOTERO.policy_digest,
                        'catalog_digest': catalog_digest(actor.catalog.values()), 'status': 'error' if actor.status == 'crash_paused' else
                        self.health.get(key, {'starting': 'pending_local', 'failed': 'error'}.get(actor.status, actor.status))}
                    for key, actor in self.supervisor.actors.items()]})
                await self.reconcile(result)
                await self.recover_launch()
            except APIError as error:
                self.notify({'type': 'status', 'status': error.code})
                if error.status in (401, 403):
                    self.stopping.set()
                    for task in self.active.values():
                        task.cancel()
                    return
                if error.code == 'DEVICE_PAUSED':
                    self.suspended = True
                    self.control_ready.clear()
                    for task in list(self.active.values()):
                        task.cancel()
                    await self.supervisor.close()
            try:
                await asyncio.wait_for(self.stopping.wait(), 15)
            except TimeoutError:
                pass

    async def recover_launch(self):
        pending = self.store.read(default={}).get('launch_pending')
        if not pending:
            return
        try:
            identifier = str(UUID(pending['request_id']))
            await self.api.request('POST', f'/requests/{identifier}/ack', body={'boot_id': self.boot_id})
        except APIError as error:
            if error.status not in (403, 404, 409, 410):
                raise
            self.notify({'type': 'status', 'status': error.code})
        self.store.update(launch_pending=None)

    async def run(self):
        self.cleanup()
        await self.reconcile(await self.api.request('GET', '/self'))
        heartbeat = asyncio.create_task(self.heartbeat())
        health = asyncio.create_task(self.probe_health())
        failures = 0
        try:
            while not self.stopping.is_set():
                await self.control_ready.wait()
                await self.accepting.wait()
                await self.slots.acquire()
                if self.stopping.is_set() or self.suspended or not self.accepting.is_set():
                    self.slots.release()
                    continue
                self.claiming = True
                try:
                    response = await self.api.request('POST', '/work/claim', body={'wait_seconds': 20})
                    failures = 0
                    job = response.get('job')
                    if job is None:
                        self.slots.release()
                        continue
                    identifier = str(UUID(job['job_id']))
                    if identifier in self.active:
                        self.slots.release()
                        continue
                    task = asyncio.create_task(self.execute(job))
                    self.active[identifier] = task
                    def completed(future, job_id=identifier):
                        self.active.pop(job_id, None)
                        self.slots.release()
                        self.work_changed.set()
                        if not future.cancelled():
                            future.exception()  # Error codes were reported, never raw tracebacks.
                    task.add_done_callback(completed)
                except APIError as error:
                    self.slots.release()
                    self.notify({'type': 'status', 'status': error.code})
                    if error.status in (401, 403):
                        break
                    delay = min(30, 2 ** min(failures, 5))
                    failures += 1
                    try:
                        await asyncio.wait_for(self.stopping.wait(), delay + random.uniform(0, .25))
                    except TimeoutError:
                        pass
                except BaseException:
                    self.slots.release()
                    raise
                finally:
                    self.claiming = False
                    self.work_changed.set()
        finally:
            heartbeat.cancel()
            health.cancel()
            for task in list(self.active.values()):
                task.cancel()
            await asyncio.gather(heartbeat, health, *list(self.active.values()), return_exceptions=True)
            await self.supervisor.close()

    def actor_for(self, service, grant):
        actor = self.supervisor.actors.get(service['id'])
        if actor is None:
            staging = private_directory(self.store.root / 'staging' / service['id']).resolve()
            config = {'instance_id': service['id'], 'scope': grant['scope'], 'roots': grant['roots'], 'staging_dir': str(staging)}
            actor = self.supervisor.register(service['id'], self.command, config, staging,
                diagnostics=lambda event: self.notify({**event, 'service_instance_id': service['id'], 'trace_id': self.boot_id}))
            actor.grant_revision = grant['grant_revision']
        return actor

    def cleanup(self, *, now=None):
        now = time.time() if now is None else now
        for identifier, record in self.journal.expired(now):
            if identifier in self.active:
                continue
            try:
                artifact = (record.get('result') or {}).get('artifact_id')
                if artifact:
                    check_path(self.store.root / 'staging' / str(UUID(record['service_instance_id'])) / (str(UUID(artifact)) + '.pdf')).unlink(missing_ok=True)
                self.journal.remove(identifier)
            except (OSError, ValueError, StateError):
                continue
        # Job deadlines are minutes; retain retry records for a full day, then
        # remove their own artifacts only. Never delete a configured source.
        for path in list(self.store.root.glob('job-*.json'))[:2000]:
            try:
                identifier = str(UUID(path.stem[4:]))
                if identifier in self.active:
                    continue
                record = self.store.read(path.stem)
                if now - record.get('created_at', now) < 24 * 3600:
                    continue
                result = record.get('result', {})
                artifact = result.get('artifact_id') if isinstance(result, dict) else None
                service = record.get('service_instance_id')
                if artifact and service:
                    target = check_path(self.store.root / 'staging' / str(UUID(service)) / (str(UUID(artifact)) + '.pdf'))
                    target.unlink(missing_ok=True)
                check_path(path).unlink(missing_ok=True)
            except (OSError, ValueError, StateError):
                continue

    async def probe_health(self):
        while not self.stopping.is_set():
            if self.suspended:
                await asyncio.sleep(15)
                continue
            for service in list(self.services.values()):
                if service.get('provider_id') != 'great-zotero' or not service.get('enabled', True) or service.get('status') != 'ready':
                    continue
                grant = self.store.read('grant-' + service['id'])
                if not grant or grant['scope'] != service_scope(service) or grant['grant_revision'] != service['grant_revision']:
                    continue
                try:
                    await self.actor_for(service, grant).call('zotero_health', {}, grant['allowed_tools'], 10)
                    self.health[service['id']] = 'ready'
                except MCPError as error:
                    self.health[service['id']] = {'ZOTERO_UNAVAILABLE': 'waiting_zotero',
                        'ZOTERO_LOCAL_API_DISABLED': 'permission_required'}.get(str(error), 'error')
            await asyncio.sleep(15)
            self.cleanup()

    def validate_job(self, job):
        if self.suspended:
            raise MCPError('device_paused')
        binding = self.store.read(default={}).get('binding', {})
        if job.get('device_id') != binding.get('device_id'):
            raise MCPError('device_mismatch')
        identifier = str(UUID(job['service_instance_id']))
        service = self.services.get(identifier)
        if not service or not service.get('enabled', True) or service.get('status') in ('revoked', 'disabled', 'pending_local'):
            raise MCPError('service_not_enabled')
        grant = self.store.read('grant-' + identifier)
        if not grant or grant['grant_revision'] != job['grant_revision'] or grant['scope'] != service_scope(service):
            raise MCPError('local_approval_required')
        if grant.get('provider_id') != 'great-zotero' or service.get('provider_id') != 'great-zotero':
            raise MCPError('provider_not_installed')
        if service.get('provider_policy_digest', ZOTERO.policy_digest) != ZOTERO.policy_digest:
            raise MCPError('provider_policy_mismatch')
        name = job['tool_name']
        if job.get('kind', 'mcp.tool.call') != 'mcp.tool.call' or name not in ZOTERO_TOOLS or name not in grant['allowed_tools']:
            raise MCPError('tool_not_allowed')
        remote_allowed = service.get('allowed_tools', [])
        if name not in remote_allowed:
            raise MCPError('tool_not_allowed')
        args = job.get('arguments', {})
        if not isinstance(args, dict) or len(json.dumps(args)) > 16000:
            raise MCPError('invalid_arguments')
        # Scope cannot be changed through any tool call, even if a provider
        # accidentally advertises a permissive input schema.
        if set(args) & {'roots', 'scope', 'library_id', 'library_type', 'staging_dir', 'command', 'env'}:
            raise MCPError('scope_override_refused')
        return service, grant

    async def renew(self, job, owner_task):
        while True:
            await asyncio.sleep(15)
            try:
                await self.retry_request('POST', f"/jobs/{job['job_id']}/renew", body=self.lease(job))
            except APIError:
                owner_task.cancel()
                return

    @staticmethod
    def lease(job):
        return {'lease_id': job['lease_id'], 'attempt': job['attempt']}

    async def retry_request(self, method, path, **kwargs):
        # Only replay idempotent control/receipt requests. Streaming uploads are
        # reopened by upload(), never replayed from an exhausted generator.
        for attempt in range(4):
            try:
                return await self.api.request(method, path, **kwargs)
            except APIError as error:
                if attempt == 3 or (error.status not in (0, 408, 429) and error.status < 500):
                    raise
                await asyncio.sleep(.5 * 2**attempt)

    async def execute(self, job):
        identifier = str(UUID(job['job_id']))
        self.notify({'type': 'job', 'job_id': identifier, 'status': 'started', 'trace_id': self.boot_id})
        renewer = None
        try:
            service, grant = self.validate_job(job)
            await self.retry_request('POST', f'/jobs/{identifier}/started', body=self.lease(job))
            renewer = asyncio.create_task(self.renew(job, asyncio.current_task()))
            identity = digest({key: job.get(key) for key in ('service_instance_id', 'grant_revision', 'tool_name', 'arguments')})
            prior = self.journal.get(identifier)
            if prior and prior.get('identity') != identity:
                raise MCPError('job_identity_changed')
            staging = private_directory(self.store.root / 'staging' / service['id']).resolve()
            record = prior or {'identity': identity, 'created_at': time.time(), 'service_instance_id': service['id'], 'phase': 'started'}
            if prior and 'result' in prior:
                result = prior['result']
            else:
                self.journal.put(identifier, record)
                actor = self.actor_for(service, grant)
                timeout = 180 if job['tool_name'] == 'zotero_prepare_attachment' else 60
                response = await actor.call(job['tool_name'], job['arguments'], grant['allowed_tools'], timeout)
                if 'structuredContent' not in response:
                    raise MCPError('missing_structured_content')
                result = response['structuredContent']
                record = {**record, 'result': result, 'phase': 'prepared'}
                self.journal.put(identifier, record)
            if job['tool_name'] == 'zotero_prepare_attachment':
                uploaded = await self.upload(job, result, staging)
                result = {**result, **uploaded}
                record = {**record, 'result': result, 'phase': 'uploaded'}
                self.journal.put(identifier, record)
            # Network failure leaves the protected completion record intact.
            await self.retry_request('POST', f'/jobs/{identifier}/result', body={**self.lease(job), 'result': result, 'failed': False})
            self.journal.put(identifier, {**record, 'phase': 'delivered'})
            if job['tool_name'] == 'zotero_health':
                migration = self.store.read('migration-' + service['id'])
                if migration and migration.get('status') == 'prepared':
                    await self.api.request('POST', f"/migrations/{service['id']}/commit", body={})
                    self.store.write({**migration, 'status': 'committed'}, 'migration-' + service['id'])
                    self.notify({'type': 'status', 'status': 'migration_committed'})
            self.notify({'type': 'job', 'job_id': identifier, 'status': 'succeeded'})
        except asyncio.CancelledError:
            self.notify({'type': 'job', 'job_id': identifier, 'status': 'cancelled'})
            raise
        except APIError as error:
            self.notify({'type': 'job', 'job_id': identifier, 'status': error.code})
        except Exception as error:
            code = str(error) if isinstance(error, MCPError) else 'local_execution_failed'
            try:
                await self.api.request('POST', f'/jobs/{identifier}/result', body={**self.lease(job), 'failed': True, 'error_code': code})
            except APIError:
                pass
            self.notify({'type': 'job', 'job_id': identifier, 'status': code})
        finally:
            if renewer:
                renewer.cancel()
                await asyncio.gather(renewer, return_exceptions=True)

    async def upload(self, job, result, staging):
        artifact_id = str(UUID(result['artifact_id']))
        path = check_path(staging / (artifact_id + '.pdf'))
        if path.resolve().parent != staging.resolve() or not path.is_file():
            raise MCPError('invalid_artifact_path')
        size = path.stat().st_size
        if not 0 < size <= 50 * 1024 * 1024 or size != result['size_bytes']:
            raise MCPError('artifact_size_mismatch')
        sha = hashlib.sha256()
        with path.open('rb') as stream:
            if not stream.read(1024).lstrip().startswith(b'%PDF-'):
                raise MCPError('invalid_pdf')
            stream.seek(0)
            while part := stream.read(65536):
                sha.update(part)
        if sha.hexdigest() != result['sha256']:
            raise MCPError('artifact_digest_mismatch')
        async def chunks():
            with path.open('rb') as stream:
                while part := stream.read(65536):
                    yield part
                    await asyncio.sleep(0)
        return await self.api.request('POST', f"/jobs/{job['job_id']}/artifacts/{artifact_id}", content=chunks(), headers={
            'Content-Type': 'application/pdf', 'X-Lease-Id': job['lease_id'], 'X-Attempt': str(job['attempt']),
            'X-Content-SHA256': result['sha256']})

    async def approve(self, instance, roots):
        if instance.get('provider_id') != 'great-zotero':
            raise MCPError('provider_not_installed')
        previous = self.supervisor.actors.pop(instance['id'], None)
        if previous:
            await previous.close()
        grant = self.store.approve(instance, service_scope(instance), roots, sorted(ZOTERO_TOOLS))
        grant['approval_state'] = 'pending'
        self.store.write(grant, 'grant-' + instance['id'])
        result = await self.deliver_approval(instance['id'], grant)
        await self.reconcile(await self.api.request('GET', '/self'))
        return result

    async def deliver_approval(self, identifier, grant):
        result = await self.api.request('POST', f'/services/{identifier}/approve', body={
            key: grant[key] for key in ('scope', 'allowed_tools', 'local_approval_digest')})
        updated = result.get('service', result)
        if ('grant_revision' not in updated or updated.get('scope') != grant['scope']
                or set(updated.get('allowed_tools', [])) != set(grant['allowed_tools'])
                or updated.get('local_approval_digest', grant['local_approval_digest']) != grant['local_approval_digest']):
            raise APIError('invalid_approval_receipt')
        self.store.write({**grant, 'grant_revision': updated['grant_revision'], 'approval_state': 'accepted'}, 'grant-' + identifier)
        return updated

    @staticmethod
    def build_id():
        try:
            return json.loads(Path(__file__).with_name('build.json').read_text(encoding='utf-8'))['build_id']
        except (OSError, ValueError, KeyError):
            return 'development'

    async def stop(self):
        self.stopping.set()
        self.control_ready.set()
        self.resume()
        for task in list(self.active.values()):
            task.cancel()
        await self.supervisor.close()

