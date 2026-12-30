"""Own the durable ingestion queue; parsers never own database publication."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import timedelta
import json
import logging
import os
from pathlib import Path
import random
import shutil
import sys
import time
from uuid import uuid4

from great_agent.db.models import utc_now
from great_agent.knowledge.publication_retry import clear_checkpoint, load_checkpoint, save_checkpoint
from great_agent.knowledge.types import PARSER_OUTPUT_MAX_BYTES, ParsedDocument
from great_agent.pg.runtime import failure
from great_agent.runtime.worker_lock import WorkerLock
from great_agent.skills.errors import SkillError

logger = logging.getLogger(__name__)
_RETRY_DELAYS = (1, 4, 16)


async def _write(operation, *args, **kwargs):
    """Don't surrender an owner lease while its transaction may still commit."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with suppress(Exception):
            await task
        raise


class ParserFailure(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class KnowledgeService:
    def __init__(self, repository, storage, *, parser_timeout_seconds=300,
                 max_pages=300, docling_artifacts=None, poll_interval_seconds=0.25, parser_resolver=None, parser_validator=None):
        self.repository, self.storage = repository, storage
        from great_agent.knowledge.creation import CreationSessions
        self.creation = CreationSessions(self,parser_validator)
        self.parser_timeout_seconds, self.max_pages = parser_timeout_seconds, max_pages
        self.docling_artifacts = docling_artifacts
        self.parser_resolver = parser_resolver
        self.poll_interval_seconds = poll_interval_seconds
        self.owner_id = str(uuid4())
        bind = repository.sessions.kw['bind']
        database = bind.great_database.parent / 'knowledge-worker' if hasattr(bind,'great_database') else bind.url.database
        self._context = getattr(bind,'great_database',None)
        self._owner_lock_path = Path(str(Path(database).resolve()) + '.knowledge')
        self._task = None
        self._lock = None
        self._process = None
        self._pending = {}

    async def start(self):
        if self._task is not None:
            return
        lock = None
        if self._context is not None:
            await asyncio.to_thread(self._context.verify_api)
        else:
            lock = WorkerLock(self._owner_lock_path)
            lock.__enter__()
            self._lock = lock
        self.owner_id = str(uuid4())
        self._pending.clear()
        try:
            recovery = asyncio.create_task(asyncio.to_thread(self.repository.recover_jobs, self.owner_id))
            try:
                await asyncio.shield(recovery)
            except asyncio.CancelledError as cancellation:
                # A thread cannot be cancelled. Keep the OS lock until recovery
                # actually finishes so it cannot invalidate a newer owner.
                with suppress(Exception):
                    await recovery
                raise cancellation
            self._task = asyncio.create_task(self._run(), name='knowledge-ingestion')
        except BaseException:
            if lock is not None:
                lock.__exit__(None, None, None)
            self._lock = None
            raise

    async def stop(self):
        task, self._task = self._task, None
        try:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        finally:
            if self._lock is not None:
                self._lock.__exit__(None, None, None)
                self._lock = None

    async def _settle(self, job_id, operation, *args, cleanup=None):
        # Every transition checks the owner and state under a new transaction.
        # A lost connection may mean the prior commit actually succeeded.
        try:
            changed = await _write(operation, job_id, self.owner_id, *args)
        except Exception as error:
            logger.error("ingestion_transition_failed job=%s action=%s error=%s",
                         job_id, operation.__name__, type(error).__name__)
            self._pending[job_id] = (time.monotonic() + 4, operation, args, cleanup)
            return
        self._pending.pop(job_id, None)
        if changed:
            await self._clear(cleanup)

    async def _clear(self, digest):
        if digest:
            try:
                await asyncio.to_thread(clear_checkpoint, self.storage, digest)
            except (ValueError, OSError):
                logger.warning("ingestion_checkpoint_cleanup_failed")

    async def _repair(self):
        # At most one cleanup attempt per poll. Unrelated documents can advance
        # even when one owner's transition persistently fails.
        for key, (due, operation, args, cleanup) in list(self._pending.items()):
            if due <= time.monotonic():
                await self._settle(key, operation, *args, cleanup=cleanup)
                break

    async def _run(self):
        next_cleanup = next_sweep = 0
        while True:
            job = None
            try:
                if self._context is not None:
                    await asyncio.to_thread(self._context.verify_api)
                now = asyncio.get_running_loop().time()
                await self._repair()
                if now >= next_sweep:
                    next_sweep = now + 30
                    # Between jobs only. A lost response to claim_job may have
                    # left an owner lease for which this process has no job ID.
                    await _write(self.repository.recover_jobs, self.owner_id,
                                 expired_before=utc_now() - timedelta(seconds=60))
                if now >= next_cleanup:
                    next_cleanup = now + 600
                    await asyncio.to_thread(self.creation.cleanup)
                # Cancellation can arrive during claim. Finish the short claim so
                # the owner can release it, instead of losing the claimed job ID.
                claim = asyncio.create_task(asyncio.to_thread(self.repository.claim_job, self.owner_id))
                try:
                    job = await asyncio.shield(claim)
                except asyncio.CancelledError as cancellation:
                    try:
                        job = await claim
                        if job:
                            await self._settle(job['id'], self.repository.release_job)
                    except Exception:
                        logger.exception('Claim/release failed during knowledge shutdown')
                    raise cancellation
                if job is None:
                    await asyncio.sleep(self.poll_interval_seconds)
                    continue
                await self._process_job(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('Knowledge queue operation failed')
                if job:
                    await self._settle(job['id'], self.repository.fail_job,
                                       'ingestion_failed', '入库异常，请检查服务日志。')
                await asyncio.sleep(self.poll_interval_seconds)

    async def _process_job(self, job):
        retry = job.get("_retry", {})
        checkpoint = retry.get("checkpoint")
        parsed = descriptor = None
        phase = "configuration"
        try:
            options = {"max_pages": self.max_pages, "artifacts_path": self.docling_artifacts}
            parser_name, media_type = job["parser_name"], job["blob"]["media_type"]
            if self.parser_resolver:
                plan = await asyncio.to_thread(self.parser_resolver, parser_name, media_type, **options)
                host_parser, descriptor = plan["host_parser"], plan["descriptor"]
            else:
                from great_agent.knowledge.parser_adapters import parser_cache_descriptor
                host_parser = parser_name
                descriptor = await asyncio.to_thread(parser_cache_descriptor, parser_name, media_type, **options)
            phase = "reservation"
            reservation = await _write(self.repository.claim_extraction, job["id"], self.owner_id, descriptor)
            if reservation == "busy":
                # Coalesce simultaneous requests once, then yield the queue.
                await asyncio.sleep(self.poll_interval_seconds)
                reservation = await _write(self.repository.claim_extraction, job["id"], self.owner_id, descriptor)
            if reservation == "finished":
                return
            if reservation == "busy":
                await self._settle(job["id"], self.repository.defer_job, {**retry, "stage": phase}, 2)
                return
            if reservation != "claimed":
                raise ValueError("unexpected extraction reservation")
            phase = "reuse"
            if job["request_id"] == "upload" and not checkpoint and await _write(
                    self.repository.reuse_parsed_job, job["id"], self.owner_id, descriptor):
                return
            phase = "checkpoint" if checkpoint else "parse"
            if checkpoint:
                parsed = await asyncio.to_thread(load_checkpoint, self.storage, job, descriptor, checkpoint)
            else:
                parsed = await self._parse({**job, "parser_name": host_parser})
            phase = "publish"
            if await _write(self.repository.mark_indexing, job['id'], self.owner_id):
                if await _write(self.repository.publish_job, job['id'], self.owner_id,
                                parsed.model_dump(mode='json'), cache_descriptor=descriptor):
                    await self._clear(checkpoint)
        except asyncio.CancelledError:
            await self._settle(job["id"], self.repository.release_job)
            raise
        except (ParserFailure, SkillError) as error:
            await self._settle(job['id'], self.repository.fail_job, error.code,
                               str(error)[:1500], cleanup=checkpoint)
        except Exception as error:
            kind = failure(error)
            attempt = retry.get("attempt", 0)
            logger.warning("ingestion_error job=%s stage=%s attempt=%s reason=%s type=%s",
                           job["id"], phase, attempt + 1, kind, type(error).__name__)
            if kind == "unknown_commit":
                try:
                    state = await asyncio.to_thread(self.repository.publication_state, job["id"], self.owner_id)
                except Exception:
                    # The transition below is itself an ownership check. It cannot
                    # requeue or overwrite a job that committed in the meantime.
                    state = "unverified"
                if state == "committed":
                    await self._clear(checkpoint)
                    return
                if state == "lost":
                    return
            if kind in ("busy", "retry_transaction", "unknown_commit") and attempt < len(_RETRY_DELAYS):
                try:
                    if parsed is not None and not checkpoint:
                        checkpoint = await asyncio.to_thread(save_checkpoint, self.storage, job, descriptor, parsed)
                except (ValueError, OSError):
                    await self._settle(job["id"], self.repository.fail_job, "checkpoint_failed",
                                       "无法保存发布重试结果，请检查存储空间。")
                    return
                delay = _RETRY_DELAYS[attempt] * random.uniform(0.85, 1.15)
                metadata = {"stage": phase, "attempt": attempt + 1, "reason": kind, "checkpoint": checkpoint}
                await self._settle(job["id"], self.repository.defer_job, metadata, delay)
                return
            # A statement timeout can be caused by the same COPY on every
            # attempt. Don't retry it, or a user cancellation, as a lock wait.
            reason = {"timeout": "statement_timeout", "cancelled": "cancelled",
                      "busy": "retry_exhausted", "retry_transaction": "retry_exhausted",
                      "unknown_commit": "commit_unconfirmed"}.get(kind, "failed")
            code = f"{phase}_{reason}"
            message = f"入库阶段 {phase} 未完成，原因 {reason}，共尝试 {attempt + 1} 次。"
            await self._settle(job["id"], self.repository.fail_job, code, message, cleanup=checkpoint)

    async def _parse(self, job):
        if self._context is not None:
            async with self._context.pdf_slot:
                return await self._parse_one(job)
        return await self._parse_one(job)

    async def _parse_one(self, job):
        blob = job['blob']
        source = self.storage.original_path(blob['original_relpath'])
        stage = self.storage.original_path(f"staging/{job['id']}/{self.owner_id}/{uuid4()}")
        stage.mkdir(parents=True, exist_ok=False)
        output = stage / 'parsed.json'
        command = [sys.executable, '-m', 'great_agent.knowledge.parse_worker', '--source', str(source),
                   '--media-type', blob['media_type'], '--parser', job['parser_name'],
                   '--output', str(output), '--max-pages', str(self.max_pages)]
        if self.docling_artifacts is not None:
            command += ['--artifacts', str(self.docling_artifacts)]
        env = {**{k:v for k,v in os.environ.items() if not any(word in k.upper() for word in ('KEY','TOKEN','SECRET','PASSWORD','CREDENTIAL'))}, 'PYTHONIOENCODING':'utf-8', 'HF_HUB_OFFLINE':'1', 'TRANSFORMERS_OFFLINE':'1'}
        # pytest fixtures and source checkouts are supported without depending on
        # an editable install in the child interpreter.
        source_root = str(Path(__file__).resolve().parents[2])
        env['PYTHONPATH'] = source_root + os.pathsep + env.get('PYTHONPATH','')
        process = None
        try:
            process = await asyncio.create_subprocess_exec(*command, env=env,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            self._process = process
            try:
                code = await asyncio.wait_for(process.wait(), timeout=self.parser_timeout_seconds)
            except asyncio.TimeoutError as error:
                raise ParserFailure('parse_timeout', '解析超过时间限制，请检查文件或调整本地解析配置。') from error
            if not output.is_file():
                raise ParserFailure('parse_failed', '解析进程没有产生结果。')
            if output.stat().st_size > PARSER_OUTPUT_MAX_BYTES:
                raise ParserFailure('parse_output_too_large', '解析结果超过大小限制。')
            raw = await asyncio.to_thread(output.read_bytes)
            if code != 0:
                try:
                    message = json.loads(raw).get('error', '解析进程失败。')
                except (ValueError, AttributeError):
                    message = '解析进程失败。'
                raise ParserFailure('parse_failed', str(message)[:1500])
            return ParsedDocument.model_validate_json(raw)
        finally:
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except asyncio.TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
            self._process = None
            await asyncio.to_thread(self._cleanup_stage, stage)

    def _cleanup_stage(self, stage):
        root = self.storage.original_path('staging')
        target = stage.resolve()
        # This exact job/owner/random UUID directory was created above. Never
        # recursively remove a computed target outside that staging subtree.
        if not target.is_relative_to(root) or target.parent.parent.parent != root:
            raise ValueError('unsafe parser staging cleanup path')
        shutil.rmtree(target, ignore_errors=False)
        for parent in (target.parent, target.parent.parent):
            with suppress(OSError):
                parent.rmdir()

    def register_staged_upload(self, base_id, filename, staged_path, parser_name="pdfplumber", *, source=None):
        self.repository.get_base(base_id, manage=True)
        blob = self.storage.store_file(staged_path, filename)
        return self.repository.register_upload(base_id=base_id,filename=filename,
            parser_name=parser_name, source=source, **blob)

    def original(self, document_id):
        from great_agent.db.knowledge_repository import KnowledgeNotFound
        document = self.repository.get_document(document_id)
        if not document['enabled']:
            raise KnowledgeNotFound('document is disabled')
        path = self.storage.original_path(document['blob']['original_relpath'])
        if not path.is_file():
            raise KnowledgeNotFound('original is unavailable')
        return path, document
