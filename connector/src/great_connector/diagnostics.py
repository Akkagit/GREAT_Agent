"""Bounded diagnostic metadata only: never tokens, paths or provider text."""
import json
import logging
from logging.handlers import RotatingFileHandler
import re
import time
from uuid import uuid4
from .state import check_path, private_directory


class Diagnostics:
    def __init__(self, root, build_id):
        directory = private_directory(root / 'diagnostics')
        self.build_id = build_id
        self.logger = logging.Logger('connector-' + uuid4().hex)
        handler = RotatingFileHandler(check_path(directory / 'events.jsonl'), maxBytes=5 * 1024 * 1024, backupCount=4, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(message)s'))
        self.logger.addHandler(handler)

    def record(self, event):
        safe = {'timestamp': time.time(), 'build_id': self.build_id}
        for key in ('type', 'status', 'event_code', 'job_id', 'service_instance_id', 'trace_id', 'operation_id', 'phase', 'layer'):
            value = event.get(key)
            if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', value):
                safe[key] = value
        for key in ('elapsed_ms', 'stderr_bytes', 'exit_code'):
            if type(event.get(key)) is int:
                safe[key] = event[key]
        if 'type' in safe or 'event_code' in safe:
            self.logger.info(json.dumps(safe, separators=(',', ':')))

    def close(self):
        for handler in self.logger.handlers:
            handler.close()
