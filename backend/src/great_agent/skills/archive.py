"""Validate the whole archive without extracting untrusted member paths."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import re
import stat
import unicodedata
from pathlib import PureWindowsPath
from zipfile import BadZipFile, ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED
import zlib

import yaml

from .errors import SkillError

MAX_UPLOAD = 32 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_ENTRY = 64 * 1024
TEXT_EXTENSIONS = {".md", ".txt", ".rst", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml"}


def compatibility(files):
    notes = ["可加载技能说明，并按需读取包内参考文本。"]
    if any("scripts" in item["path"].lower().split("/") or
           item["path"].lower().endswith((".py", ".js", ".sh", ".ps1", ".exe", ".bat", ".cmd"))
           for item in files):
        notes.append("已保存包内脚本；当前工作区不执行技能脚本，也不会安装其依赖。")
    return {"mode": "instructions_only", "notes": notes}


def invalid(message):
    return SkillError("invalid_skill_archive", message)


def validate_path(path):
    parts = path.split("/")
    if (not path or len(path) > 1024 or len(parts) > 64 or any(
        not part or len(part) > 255 or part in {".", ".."} or part.endswith((" ", "."))
        or PureWindowsPath(part).is_reserved() or re.search(r'[<>:"\\|?*\x00-\x1f\x7f]', part)
        for part in parts
    )):
        raise invalid("技能包包含无效或不安全的文件路径。")
    return path


def metadata(data, entry):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise invalid("SKILL.md 需要使用 UTF-8 编码。") from None
    if not text.strip() or "\x00" in text:
        raise invalid("SKILL.md 缺少有效文本。")
    lines = text.splitlines()
    fields = {}
    body = lines
    if lines[0].strip() == "---":
        try:
            end = next(i for i in range(1, len(lines)) if lines[i].strip() in {"---", "..."})
            node = yaml.compose("\n".join(lines[1:end]), Loader=yaml.BaseLoader)
            if not isinstance(node, yaml.MappingNode):
                raise ValueError
            fields = {k.value: v.value for k, v in node.value
                      if isinstance(k, yaml.ScalarNode) and isinstance(v, yaml.ScalarNode)}
            body = lines[end + 1:]
        except (StopIteration, ValueError, yaml.YAMLError, RecursionError):
            raise invalid("SKILL.md 的 YAML 元数据格式有误。") from None
    heading = next((line.strip().lstrip("#").strip() for line in body if line.strip()), "")
    directory = entry.rpartition("/")[0].rpartition("/")[-1]
    return {"name": (fields.get("name") or directory or heading or "Skill")[:200],
            "description": (fields.get("description") or heading)[:2000],
            "license": fields.get("license", "")[:2000]}


def inspect_archive(data, selected_path=None):
    if len(data) > MAX_UPLOAD:
        raise invalid("ZIP 文件超过 32 MiB。")
    paths = {}
    explicit = set()
    total = 0
    candidates = []
    files = []
    selected = selected_path.strip("/") if selected_path else ""
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 2000:
                raise invalid("ZIP 条目超过 2000 个。")
            for item in members:
                directory = item.is_dir()
                path = item.orig_filename.removesuffix("/") if directory else item.orig_filename
                validate_path(path)
                mode = stat.S_IFMT(item.external_attr >> 16)
                if (item.flag_bits & 1 or item.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                        or mode not in {0, stat.S_IFDIR if directory else stat.S_IFREG}
                        or (item.external_attr & 0x400) or directory and item.file_size):
                    raise invalid("ZIP 条目类型或压缩方式不受支持。")
                if path in explicit:
                    raise invalid("ZIP 包含重复条目。")
                explicit.add(path)
                parts = path.split("/")
                for index in range(len(parts)):
                    prefix = "/".join(parts[:index + 1])
                    key = unicodedata.normalize("NFC", prefix).casefold()
                    definition = (prefix, index < len(parts) - 1 or directory)
                    if paths.setdefault(key, definition) != definition:
                        raise invalid("ZIP 文件路径重名或发生目录冲突。")
                total += item.file_size
                if total > MAX_EXPANDED:
                    raise invalid("ZIP 解压后超过 64 MiB。")
                if directory:
                    continue
                entry = parts[-1] == "SKILL.md"
                if entry and item.file_size > MAX_ENTRY:
                    raise invalid("SKILL.md 超过 64 KiB。")
                # Reading every member verifies its CRC before offering a preview.
                with archive.open(item) as source:
                    digest = sha256()
                    if entry:
                        content = source.read(MAX_ENTRY + 1)
                        digest.update(content)
                    else:
                        while chunk := source.read(65536):
                            digest.update(chunk)
                files.append({"path": path, "size": item.file_size, "sha256": digest.hexdigest()})
                if entry and (not selected or path == selected or path.startswith(selected + "/")):
                    candidates.append({"entry_path": path, **metadata(content, path)})
    except (BadZipFile, EOFError, UnicodeError, zlib.error, NotImplementedError, OSError):
        raise invalid("ZIP 内容损坏或格式不受支持。") from None
    if not candidates:
        raise invalid("指定范围内没有 SKILL.md。")
    for candidate in candidates:
        prefix = candidate["entry_path"].removesuffix("SKILL.md")
        contents = [{**item, "path": item["path"][len(prefix):]} for item in files if item["path"].startswith(prefix)]
        candidate.update(files=contents, compatibility=compatibility(contents))
    return sorted(candidates, key=lambda item: item["entry_path"])


def build_version(raw, entry_path, target):
    prefix = entry_path.removesuffix("SKILL.md")
    files = []
    with ZipFile(BytesIO(raw)) as source, ZipFile(target, "w") as dest:
        for path in sorted(source.namelist()):
            if path.endswith("/") or not path.startswith(prefix):
                continue
            relative = path[len(prefix):]
            content = source.read(path)
            member = ZipInfo(relative)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            dest.writestr(member, content, compress_type=ZIP_DEFLATED)
            files.append({"path": relative, "size": len(content), "sha256": sha256(content).hexdigest()})
    return files
