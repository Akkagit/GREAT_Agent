from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import math
from pathlib import PureWindowsPath
import re
import shlex
import xml.etree.ElementTree as ET

from .catalog import COMMON, INPUTS, VARIANTS, fields_for, required_roles


class ConfigurationError(ValueError):
    pass


def parse_xml(content: str):
    if len(content.encode("utf-8")) > 2 * 1024 * 1024:
        raise ConfigurationError("XML 不得超过 2 MiB。")
    # No external entities or DTD, including declarations hidden by UTF-16 input.
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", content, re.I):
        raise ConfigurationError("不支持包含 DTD 或实体声明的 XML。")
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        root = ET.fromstring(content, parser=parser)
    except (ET.ParseError, ValueError) as error:
        raise ConfigurationError("XML 格式错误，请检查节点和编码。") from error
    if root.tag != "config" or root.find("gen") is None or root.find("inputs") is None or root.find("outputs") is None:
        raise ConfigurationError("需要包含 gen、inputs、outputs 的 GREAT config XML。")
    nodes = list(root.iter())
    if len(nodes) > 10000:
        raise ConfigurationError("XML 节点过多。")
    def depth(node, level=0):
        if level > 24:
            raise ConfigurationError("XML 嵌套层级过深。")
        for child in node:
            depth(child, level + 1)
    depth(root)
    for parent in nodes:
        tags = [child.tag for child in parent if isinstance(child.tag, str)]
        if parent is root or parent.tag in {"gen", "inputs", "outputs", "process", "ambiguity", "gps", "glo", "gal", "bds", "qzs"}:
            if len(tags) != len(set(tags)):
                raise ConfigurationError(f"{parent.tag} 包含重复节点，无法唯一修改。")
    return root


def node_text(node):
    # ElementTree.itertext() also yields comment bodies when comments are kept.
    return (node.text or "") + "".join(
        (node_text(child) if isinstance(child.tag, str) else "") + (child.tail or "") for child in node
    )


def read(root, path):
    if "/@" in path:
        element, attribute = path.split("/@")
        node = root.find(element)
        return node.get(attribute) if node is not None else None
    node = root.find(path)
    return " ".join(node_text(node).split()).strip('"') if node is not None else None


def write(root, path, value):
    element, _, attribute = path.partition("/@")
    node = root
    for tag in element.split("/"):
        child = node.find(tag)
        if child is None:
            child = ET.SubElement(node, tag)
        node = child
    text = str(value).lower() if isinstance(value, bool) else str(value)
    if attribute:
        node.set(attribute, text)
    else:
        node.text = f" {text} "
        for child in node:
            child.tail = None


def normalize(field, value):
    if field.kind in {"number", "integer"}:
        if isinstance(value, bool):
            raise ConfigurationError(f"{field.label} 需要数值。")
        try:
            number = float(value)
        except (ValueError, TypeError) as error:
            raise ConfigurationError(f"{field.label} 需要数值。") from error
        if not math.isfinite(number) or (field.minimum is not None and number < field.minimum) or (field.maximum is not None and number > field.maximum):
            raise ConfigurationError(f"{field.label} 超出允许范围。")
        if field.kind == "integer" and not number.is_integer():
            raise ConfigurationError(f"{field.label} 需要整数。")
        return int(number) if number.is_integer() else number
    if field.kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return value.strip().lower() == "true"
        raise ConfigurationError(f"{field.label} 需要 true / false。")
    if not isinstance(value, str) or len(value) > 16384:
        raise ConfigurationError(f"{field.label} 格式错误。")
    text = " ".join(value.split()).strip('"')
    if field.kind == "datetime":
        try:
            return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
        except ValueError as error:
            raise ConfigurationError(f"{field.label} 使用 YYYY-MM-DD HH:MM:SS。") from error
    if field.kind in {"tokens", "stations", "bands"}:
        tokens = text.upper().replace(",", " ").replace("，", " ").split()
        if not tokens or len(tokens) != len(set(tokens)):
            raise ConfigurationError(f"{field.label} 不能为空或重复。")
        if field.kind == "tokens" and any(token not in field.choices for token in tokens):
            raise ConfigurationError(f"{field.label} 包含未支持的系统。")
        if field.kind == "stations" and any(not re.fullmatch(r"[A-Z0-9]{4,9}", token) for token in tokens):
            raise ConfigurationError("测站代码应为 4–9 位字母或数字。")
        if field.kind == "bands" and any(not re.fullmatch(r"[1-9]", token) for token in tokens):
            raise ConfigurationError("频段使用不重复的 1–9 数字。")
        return " ".join(tokens)
    if field.choices and text not in field.choices:
        raise ConfigurationError(f"{field.label} 不在当前版本支持的选项中。")
    return text


def inspect(content: str, variant: str, task: str, changes: dict | None = None):
    profile = VARIANTS.get(variant)
    if profile is None or task not in profile["tasks"]:
        raise ConfigurationError("程序配置版本与任务类型不匹配。")
    root = parse_xml(content)
    if variant == "pvt_native":
        if root.find("process/pos_kin") is None or root.find("process/frequency") is None:
            raise ConfigurationError("此 XML 不符合 PVT 原生参数结构。")
        is_rtk = root.find("gen/base") is not None or root.find("gen/rover") is not None
        if is_rtk != (task == "RTKFLT"):
            raise ConfigurationError("XML 的 PPP / RTK 结构与所选任务不一致。")
    else:
        mode = read(root, "process/@updmode" if variant == "upd_classic" else "ambiguity/upd")
        if mode != task:
            raise ConfigurationError("XML 的 UPD 模式或配置版本与所选任务不一致。")
    definitions = [field for field in fields_for(variant, task) if read(root, field.path) is not None]
    ids = {field.id for field in definitions}
    if changes and set(changes) - ids:
        raise ConfigurationError("修改包含当前算例未支持的字段。")
    for field in COMMON + (tuple(f for f in fields_for(variant, task) if f.id in {"base", "rover"}) if task == "RTKFLT" else ()):
        if read(root, field.path) is None:
            raise ConfigurationError(f"算例缺少必要参数：{field.label}。")
    original = {field.id: normalize(field, read(root, field.path)) for field in definitions}
    values = dict(original)
    for field in definitions:
        if changes and field.id in changes:
            values[field.id] = normalize(field, changes[field.id])
        write(root, field.path, values[field.id])
    if values["begin"] >= values["end"]:
        raise ConfigurationError("结束时间必须晚于开始时间。")
    for system in values["systems"].lower().split():
        bands = str(values.get(f"{system}_band", "")).split()
        count = values.get("frequency", 3 if task in {"EWL", "EWL_epoch"} else 2)
        if len(bands) < count:
            raise ConfigurationError(f"{system.upper()} 的频段数少于当前任务所需频率数，请一并调整频段。")
        frequencies = str(values.get(f"{system}_freq", "")).split()
        if frequencies and len(frequencies) != len(bands):
            raise ConfigurationError(f"{system.upper()} 的频段与频率序号数量不一致。")
    if task == "RTKFLT":
        stations = set(values["stations"].split())
        base, rover = set(values["base"].split()), set(values["rover"].split())
        if len(base) != 1 or base & rover or not (base | rover) <= stations:
            raise ConfigurationError("基准站和流动站需在参与测站中，且不能重叠。")
    required = required_roles(variant, task, values)
    inputs = root.find("inputs")
    slots, unknown = [], []
    present_roles = set()
    for node in inputs:
        if not isinstance(node.tag, str):
            continue
        if node.tag not in INPUTS or any(isinstance(c.tag, str) for c in node):
            unknown.append(node.tag)
            continue
        label, role = INPUTS[node.tag]
        present_roles.add(role)
        raw = node_text(node)
        try:
            paths = [p.strip('"') for p in shlex.split(raw, posix=False)]
        except ValueError as error:
            raise ConfigurationError(f"{node.tag} 的文件列表格式有误。") from error
        for index, path in enumerate(paths or [""]):
            slots.append({"id": f"{node.tag}:{index}", "tag": node.tag, "role": role,
                          "label": "宽巷产品 WL UPD" if task == "NL" and role == "upd" else label,
                          "requested": path, "required": role in required})
    for role in sorted(required - present_roles):
        tag = next(tag for tag, (_, candidate) in INPUTS.items() if candidate == role)
        label = INPUTS[tag][0]
        slots.append({"id": f"{tag}:0", "tag": tag, "role": role, "label": label, "requested": "", "required": True})
    return {"root": root, "fields": [f.public() for f in definitions], "values": values,
            "original_values": original, "inputs": slots, "unknown_inputs": unknown,
            "outputs": [n.tag for n in root.find("outputs") if isinstance(n.tag, str)],
            "inherited_note": "未修改的其他 XML 节点、属性及注释随算例保留；输入与输出路径在导出时重新绑定。"}


def render(configuration, bindings: dict, excluded: list[str]):
    root = deepcopy(configuration["root"])
    inputs = root.find("inputs")
    for node in list(inputs):
        inputs.remove(node)
    inputs.text = None
    for tag in dict.fromkeys(slot["tag"] for slot in configuration["inputs"]):
        if tag in excluded:
            continue
        paths = [bindings[slot["id"]] for slot in configuration["inputs"] if slot["tag"] == tag]
        ET.SubElement(inputs, tag).text = "\n      " + "\n      ".join(paths) + "\n    "
    outputs = root.find("outputs")
    for node in outputs:
        if not isinstance(node.tag, str):
            continue
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,31}", node.tag):
            raise ConfigurationError("暂不支持此输出节点名称。")
        if any(isinstance(c.tag, str) for c in node):
            raise ConfigurationError("暂不支持嵌套的输出路径节点。")
        if node.text and node.text.strip():
            filename = PureWindowsPath(node.text.strip()).name
            filename = re.sub(r"[^A-Za-z0-9_$().-]", "_", filename).replace("..", "_")[:180] or node.tag
            node.text = f" results/{node.tag}/{filename} "
        for attribute in ("path", "file", "filename"):
            if attribute in node.attrib:
                node.set(attribute, f"results/{node.tag}/{node.tag}.log")
        for child in node:
            child.tail = None
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode")
