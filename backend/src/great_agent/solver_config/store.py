from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import shutil
from uuid import UUID, uuid4
import zipfile

from .xml_config import ConfigurationError, inspect, render
from .catalog import INPUTS, required_roles


class Conflict(ConfigurationError):
    pass


def identifier(value: str):
    try:
        return str(UUID(value))
    except ValueError as error:
        raise ConfigurationError("配置或文件标识无效。") from error


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


class ConfigurationStore:
    """Account-owned append-only JSON revisions, independent of the legacy plan DB.

    A revision is published atomically only after its complete bytes are on
    disk. Windows rename refuses an existing destination; POSIX uses link.
    Competing accepts cannot overwrite the same revision.
    No uploaded XML or file is ever supplied to a process by this service.
    """

    def __init__(self, root: Path, *, max_file_bytes=256 * 1024**2, max_files=1000, max_total_bytes=4 * 1024**3,
                 owner_limit=None, station_limit=None, reserve_bytes=0):
        resolved = str(root.resolve())
        # Extended paths support deep user directories and Windows sandbox temp
        # roots without requiring a machine-wide long-path registry setting.
        if os.name == "nt" and not resolved.startswith("\\\\?\\"):
            resolved = "\\\\?\\UNC\\" + resolved[2:] if resolved.startswith("\\\\") else "\\\\?\\" + resolved
        self.root = Path(resolved)
        self.max_file_bytes, self.max_files, self.max_total_bytes = max_file_bytes, max_files, max_total_bytes
        self.owner_limit = owner_limit or max_total_bytes
        self.station_limit = station_limit
        self.reserve_bytes = reserve_bytes
        self.lock = threading.RLock()

    def owner_root(self, owner):
        return self.root / hashlib.sha256(owner.encode()).hexdigest()

    def directory(self, owner, config_id):
        path = self.owner_root(owner) / identifier(config_id)
        if not (path / "original.xml").is_file():
            raise FileNotFoundError("配置不存在或无权访问。")
        return path

    def _publish(self, target: Path, value):
        temp = target.with_name(f".{uuid4()}.tmp")
        try:
            with temp.open("x", encoding="utf-8") as handle:
                json.dump(value, handle, ensure_ascii=False, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                if os.name == "nt":
                    os.rename(temp, target)
                else:
                    os.link(temp, target)
            except FileExistsError as error:
                raise Conflict("配置已更新，请重新读取后再提交。") from error
        finally:
            temp.unlink(missing_ok=True)

    def create(self, owner, variant, task, content, filename, *, source="xml"):
        inspect(content, variant, task)
        config_id = str(uuid4())
        directory = self.owner_root(owner) / config_id
        (directory / "revisions").mkdir(parents=True)
        (directory / "files").mkdir()
        (directory / "proposals").mkdir()
        revision = {"id": config_id, "revision": 1, "variant": variant, "task": task,
                    "filename": filename, "source": source, "changes": {}, "bindings": {}, "excluded": [],
                    "created_at": datetime.now(timezone.utc).isoformat()}
        self._publish(directory / "revisions" / "00000001.json", revision)
        (directory / "source.tmp").write_text(content, encoding="utf-8")
        os.rename(directory / "source.tmp", directory / "original.xml")
        return self.get(owner, config_id)

    def _read(self, owner, config_id):
        directory = self.directory(owner, config_id)
        revision = sorted((directory / "revisions").glob("[0-9]*.json"))[-1]
        return directory, json.loads(revision.read_text(encoding="utf-8"))

    def _configuration(self, directory, revision):
        configuration = inspect((directory / "original.xml").read_text(encoding="utf-8"), revision["variant"], revision["task"], revision["changes"])
        files = {f["id"]: f for f in self.assets(directory)}
        for tag, ids in revision.get("role_files", {}).items():
            template = next((slot for slot in configuration["inputs"] if slot["tag"] == tag), None)
            if template is None:
                label, role = INPUTS[tag]
                template = {"tag": tag, "role": role, "label": label,
                            "required": role in required_roles(revision["variant"], revision["task"], configuration["values"])}
            configuration["inputs"] = [slot for slot in configuration["inputs"] if slot["tag"] != tag]
            configuration["inputs"].extend({**template, "id": f"{tag}:{index}", "requested": files[file_id]["relative_path"]} for index, file_id in enumerate(ids))
        return configuration

    def assets(self, directory):
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted((directory / "files").glob("*/metadata.json"))]

    def get(self, owner, config_id):
        directory, revision = self._read(owner, config_id)
        configuration = self._configuration(directory, revision)
        return {**revision, **{k: v for k, v in configuration.items() if k != "root"},
                "files": self.assets(directory), "execution_supported": False}

    def list(self, owner):
        path = self.owner_root(owner)
        if not path.exists():
            return []
        items = []
        for directory in path.iterdir():
            if directory.is_dir() and (directory / "original.xml").is_file():
                _, revision = self._read(owner, directory.name)
                items.append({key: revision[key] for key in ("id", "revision", "variant", "task", "filename", "created_at")})
        return sorted(items, key=lambda r: r["created_at"], reverse=True)

    def update(self, owner, config_id, expected, *, changes=None, bindings=None, excluded=None, role_files=None):
        directory, revision = self._read(owner, config_id)
        if revision["revision"] != expected:
            raise Conflict("配置已更新，请重新读取后再提交。")
        candidate = {**revision, "revision": expected + 1}
        candidate["changes"] = {**revision["changes"], **(changes or {})}
        candidate["bindings"] = {**revision["bindings"], **(bindings or {})}
        candidate["excluded"] = excluded if excluded is not None else revision["excluded"]
        if role_files:
            current_inputs = self._configuration(directory, candidate)["inputs"]
            allowed_tags = {slot["tag"] for slot in current_inputs}
            available = {asset["id"] for asset in self.assets(directory)}
            for tag, ids in role_files.items():
                if tag not in allowed_tags or not ids or len(ids) > self.max_files or len(ids) != len(set(ids)) or not set(ids) <= available:
                    raise ConfigurationError("本类文件列表必须来自当前配置的上传文件，且非空、不重复。")
            candidate["role_files"] = {**revision.get("role_files", {}), **role_files}
            candidate["bindings"] = {key: value for key, value in candidate["bindings"].items() if key.split(":")[0] not in role_files}
            for tag, ids in role_files.items():
                candidate["bindings"].update({f"{tag}:{index}": file_id for index, file_id in enumerate(ids)})
        configuration = self._configuration(directory, candidate)
        slots = {s["id"] for s in configuration["inputs"]}
        tags = {s["tag"] for s in configuration["inputs"]}
        required_tags = {s["tag"] for s in configuration["inputs"] if s["required"]}
        if set(candidate["bindings"]) - slots or set(candidate["excluded"]) - tags or required_tags.intersection(candidate["excluded"]):
            raise ConfigurationError("输入绑定或排除项不符合当前任务需求。")
        assets = {a["id"] for a in self.assets(directory)}
        if any(value is not None and value not in assets for value in candidate["bindings"].values()):
            raise ConfigurationError("绑定文件不属于本次配置。")
        self._publish(directory / "revisions" / f"{expected + 1:08d}.json", candidate)
        return self.get(owner, config_id)

    def original(self, owner, config_id):
        return (self.directory(owner, config_id) / "original.xml").read_text(encoding="utf-8")

    def begin_upload(self, owner, config_id, name, size):
        if size <= 0 or size > self.max_file_bytes:
            raise ConfigurationError(f"文件需非空且不超过 {self.max_file_bytes // 1024**2} MiB。")
        normalized = name.replace("\\", "/")
        if len(normalized) > 512 or normalized.startswith("/") or any(part in {"", ".", ".."} for part in normalized.split("/")) or re.search(r"[:\x00-\x1f]", normalized):
            raise ConfigurationError("文件相对路径无效。")
        if Path(normalized).suffix.lower() in {".exe", ".dll", ".bat", ".cmd", ".ps1", ".py", ".sh", ".js", ".html", ".xml", ".zip", ".7z"}:
            raise ConfigurationError("请选择 GNSS 数据文件；不接收程序、脚本、XML 或压缩包。")
        with self.lock:
            directory = self.directory(owner, config_id)
            entries = list((directory / "files").iterdir())
            size_total = 0
            for entry in entries:
                meta = entry / "metadata.json"
                if not meta.exists():
                    meta = entry / "pending.json"
                if meta.exists():
                    size_total += json.loads(meta.read_text(encoding="utf-8"))["size"]
            # Per-account quota includes both completed and reserved uploads.
            owner_total = 0
            for meta in self.owner_root(owner).glob("*/files/*/*.json"):
                owner_total += json.loads(meta.read_text(encoding="utf-8"))["size"]
            if len(entries) >= self.max_files or size_total + size > self.max_total_bytes or owner_total + size > self.owner_limit:
                raise ConfigurationError("文件数量或账号上传总量达到上限，请改用较小的数据集。")
            if self.station_limit is not None:
                station = sum(json.loads(p.read_text(encoding="utf-8"))["size"]
                              for p in self.root.glob("*/*/files/*/*.json"))
                if station + size > self.station_limit:
                    raise ConfigurationError("本站配置附件空间已达上限。")
            if self.reserve_bytes and shutil.disk_usage(directory).free < size + self.reserve_bytes:
                raise ConfigurationError("磁盘预留空间不足。")
            token = str(uuid4())
            target = directory / "files" / token
            target.mkdir()
            metadata = {"id": token, "name": normalized.split("/")[-1], "relative_path": normalized, "size": size}
            (target / "pending.json").write_text(json.dumps(metadata), encoding="utf-8")
        return token, target / "upload.part"

    def finish_upload(self, owner, config_id, token):
        with self.lock:
            target = self.directory(owner, config_id) / "files" / identifier(token)
            metadata = json.loads((target / "pending.json").read_text(encoding="utf-8"))
            staged = target / "upload.part"
            if staged.stat().st_size != metadata["size"]:
                raise ConfigurationError("上传大小与文件清单不符，请重新上传。")
            metadata["sha256"] = digest(staged)
            suffix = Path(metadata["name"]).suffix
            suffix = suffix.lower() if re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", suffix) else ".dat"
            metadata["storage_path"] = f"files/{token}/data{suffix}"
            staged.rename(target / ("data" + suffix))
            self._publish(target / "metadata.json", metadata)
            (target / "pending.json").unlink()
            return metadata

    def abort_upload(self, owner, config_id, token):
        with self.lock:
            target = self.directory(owner, config_id) / "files" / identifier(token)
            if not (target / "metadata.json").exists():
                for child in target.iterdir():
                    child.unlink()
                target.rmdir()

    def prepare_proposal(self, owner, config_id, expected, changes):
        directory, revision = self._read(owner, config_id)
        if revision["revision"] != expected:
            raise Conflict("配置已更新，请重新生成修改提案。")
        configuration = self._configuration(directory, {**revision, "changes": {**revision["changes"], **changes}})
        current = self._configuration(directory, revision)
        normalized = {key: value for key, value in configuration["values"].items() if value != current["values"][key]}
        if not normalized:
            raise ConfigurationError("没有可应用的参数变化，请明确描述需要修改的参数。")
        labels = {f["id"]: f["label"] for f in configuration["fields"]}
        proposal = {"id": str(uuid4()), "base_revision": expected, "changes": normalized,
                    "diff": [{"field": key, "label": labels[key], "before": current["values"][key], "after": value} for key, value in normalized.items()]}
        self._publish(directory / "proposals" / f"{proposal['id']}.json", proposal)
        return proposal

    def accept(self, owner, config_id, proposal_id):
        directory = self.directory(owner, config_id)
        proposal = json.loads((directory / "proposals" / f"{identifier(proposal_id)}.json").read_text(encoding="utf-8"))
        return self.update(owner, config_id, proposal["base_revision"], changes=proposal["changes"])

    def check(self, owner, config_id, expected):
        directory, revision = self._read(owner, config_id)
        if revision["revision"] != expected:
            raise Conflict("配置已更新，请重新检查输入。")
        configuration = self._configuration(directory, revision)
        assets = {a["id"]: a for a in self.assets(directory)}
        issues = [f"未适配的输入节点：{tag}" for tag in configuration["unknown_inputs"]]
        resolved, used = {}, {}
        for slot in configuration["inputs"]:
            if slot["tag"] in revision["excluded"]:
                continue
            asset = assets.get(revision["bindings"].get(slot["id"]))
            if asset is None:
                issues.append(f"{slot['label']}：尚未绑定 {slot['requested'] or '输入文件'}")
                continue
            path = directory / asset["storage_path"]
            if not path.is_file() or path.stat().st_size != asset["size"] or digest(path) != asset["sha256"]:
                issues.append(f"{asset['name']}：文件缺失或内容已变化，请重新上传。")
                continue
            resolved[slot["id"]] = asset["storage_path"]
            used[asset["id"]] = asset
        xml = render(configuration, resolved, revision["excluded"]) if not issues else None
        # Hashing may be slow. Do not return a successful check of a stale plan.
        if self._read(owner, config_id)[1]["revision"] != expected:
            raise Conflict("检查期间配置已变化，请重新检查。")
        return {"revision": expected, "ready": not issues, "issues": issues, "xml": xml,
                "sha256": hashlib.sha256(xml.encode()).hexdigest() if xml else None,
                "files": list(used.values()), "execution_supported": False,
                "note": "此检查验证文件绑定及完整性；不代替 GNSS 内容、覆盖时段和数值结果验收。"}

    def bundle(self, owner, config_id, expected):
        checked = self.check(owner, config_id, expected)
        if not checked["ready"]:
            raise ConfigurationError("输入检查未通过，不能导出运行配置包。")
        directory, revision = self._read(owner, config_id)
        if revision["revision"] != expected:
            raise Conflict("配置已更新，请重新检查后导出。")
        folder = directory / "exports" / str(uuid4())
        folder.mkdir(parents=True)
        target = folder / "configuration.zip"
        manifest = {"variant": revision["variant"], "task": revision["task"], "revision": expected,
                    "xml_sha256": checked["sha256"], "files": checked["files"], "execution_supported": False}
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("config.xml", checked["xml"])
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            archive.writestr("README.txt", "此包不包含解算程序。请先核对程序版本、config.xml 及数据内容。\n从解压目录手工调用匹配的 GREAT 程序 -x config.xml。\n网页未启动解算。\n")
            configuration = self._configuration(directory, revision)
            for tag in configuration["outputs"]:
                archive.writestr(f"results/{tag}/", "")
            for asset in checked["files"]:
                path = directory / asset["storage_path"]
                archive.write(path, asset["storage_path"])
                if digest(path) != asset["sha256"]:
                    target.unlink(missing_ok=True)
                    raise ConfigurationError("打包期间输入文件变化，请重新上传后检查。")
        return target
