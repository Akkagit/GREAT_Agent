"""Host-supported parser identities; installed skills cannot introduce code."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
from pathlib import Path

from great_agent.knowledge.parsers import (
    PUBLISHER_TERMS_FILTER_VERSION, chunk_config, element_config,
)
from great_agent.knowledge.retrieval_profile import use_v3

ADAPTER_VERSION = 'normalized-document-1'
SUPPORTED_PARSERS = {'pdfplumber': '文字提取', 'docling': 'Docling（本地模型）'}


def _version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return 'unavailable'


def parser_availability(name, artifacts_path=None):
    if name not in SUPPORTED_PARSERS:
        return False, '尚未接入该解析器适配器。'
    if _version(name) == 'unavailable':
        return False, '解析器依赖尚未安装。'
    if name == 'docling':
        root = Path(artifacts_path) if artifacts_path else None
        if root is None or not root.is_dir() or not any(
                p.suffix.lower() in {'.safetensors', '.pt', '.pth', '.onnx'} for p in root.rglob('*')):
            return False, '尚未配置完整的本地 Docling 模型。'
    return True, ''


def parser_cache_descriptor(parser_name, media_type, *, max_pages, artifacts_path=None):
    """Describe extraction/normalization settings before launching a worker."""
    if parser_name not in SUPPORTED_PARSERS or media_type not in {'application/pdf', 'text/plain', 'text/markdown'}:
        raise ValueError('unsupported parser or document media type')
    if type(max_pages) is not int or not 1 <= max_pages <= 300:
        raise ValueError('page limit must be between 1 and 300')
    actual = parser_name if media_type == 'application/pdf' else 'text'
    v3 = actual != 'text' and use_v3()
    config = {'media_type': media_type, 'max_pages': max_pages,
              **chunk_config(v3=v3),
              'publisher_terms_filter_version': PUBLISHER_TERMS_FILTER_VERSION,
              **element_config(actual, v3=v3)}
    if actual == 'docling':
        root = Path(artifacts_path).resolve() if artifacts_path else None
        # Model directory changes invalidate reuse; no downloads/import needed.
        entries = sorted((str(p.relative_to(root)).replace('\\', '/'), p.stat().st_size, p.stat().st_mtime_ns)
                         for p in root.rglob('*') if p.is_file()) if root and root.is_dir() else []
        config.update(artifacts_path=str(root) if root else None,
                      artifacts_revision=hashlib.sha256(json.dumps(entries).encode()).hexdigest(),
                      do_ocr=False, enable_remote_services=False, offline=True)
    return {'name': actual, 'version': '1' if actual == 'text' else _version(actual),
            'config': config, 'adapter_version': ADAPTER_VERSION}
