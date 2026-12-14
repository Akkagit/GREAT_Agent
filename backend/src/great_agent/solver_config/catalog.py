from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Field:
    id: str
    label: str
    path: str
    kind: str = "text"
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    group: str = "基础参数"

    def public(self):
        return asdict(self)


COMMON = (
    Field("begin", "开始时间", "gen/beg", "datetime"),
    Field("end", "结束时间", "gen/end", "datetime"),
    Field("interval", "采样间隔（秒）", "gen/int", "number", minimum=0.01, maximum=86400),
    Field("systems", "卫星系统", "gen/sys", "tokens", ("GPS", "GLO", "GAL", "BDS", "QZS", "SBS")),
    Field("stations", "参与测站", "gen/rec", "stations"),
)
PVT = (
    Field("kinematic", "动态模式", "process/pos_kin", "boolean", group="定位设置"),
    Field("frequency", "使用频率数", "process/frequency", "integer", minimum=1, maximum=5, group="定位设置"),
    Field("ambiguity", "模糊度策略", "ambiguity/fix_mode", "select", ("NO", "SEARCH"), group="定位设置"),
    Field("combination", "观测组合", "process/obs_combination", "select", ("IONO_FREE", "RAW_ALL", "RAW_MIX"), group="定位设置"),
    Field("elevation", "截止高度角（度）", "process/minimum_elev", "number", minimum=0, maximum=90, group="定位设置"),
    Field("reset", "重置周期（小时）", "filter/@reset_par", "number", minimum=0, maximum=24, group="定位设置"),
)
RTK = (
    Field("base", "基准站", "gen/base", "stations", group="RTK 设置"),
    Field("rover", "流动站", "gen/rover", "stations", group="RTK 设置"),
)
INPUTS = {
    "rinexo": ("观测 RINEX", "observation"), "rinexn": ("导航 RINEX", "navigation"),
    "sp3": ("精密轨道 SP3", "orbit"), "rinexc": ("精密钟差 CLK", "clock"), "clk": ("精密钟差 CLK", "clock"),
    "bias": ("偏差产品", "bias"), "biabern": ("偏差产品 DCB", "bias"),
    "ambflag": ("周跳标记 AMBFLAG", "ambflag"), "ambflag13": ("周跳标记 AMBFLAG13", "ambflag13"),
    "ambupd": ("浮点模糊度 AMBUPD", "ambupd"), "upd": ("UPD 产品", "upd"), "ifcb": ("IFCB", "ifcb"),
    "atx": ("天线模型 ATX", "antenna"), "antenna": ("天线模型 ATX", "antenna"),
    "blq": ("海洋负荷 BLQ", "tide"), "tide": ("海洋负荷 BLQ", "tide"),
    "eop": ("地球自转参数", "erp"), "erp": ("地球自转参数", "erp"), "poleut1": ("地球自转参数", "erp"),
    "de": ("行星星历", "planetary"), "DE": ("行星星历", "planetary"), "planetary": ("行星星历", "planetary"),
    "sinex": ("测站坐标 SINEX", "sinex"), "leapsecond": ("闰秒表", "leapsecond"),
}
VARIANTS = {
    "pvt_native": {"id": "pvt_native", "program": "great_pvt", "label": "PVT 原生 XML", "tasks": ["PPPFLT", "RTKFLT"]},
    "upd_classic": {"id": "upd_classic", "program": "great_upd", "label": "独立 UPD · process/updmode", "tasks": ["WL", "EWL", "EWL_epoch", "NL"]},
    "upd_if": {"id": "upd_if", "program": "great_upd", "label": "UPD IF 分支 · ambiguity/upd", "tasks": ["WL", "EWL", "NL"]},
}


def catalog():
    return {
        "programs": [
            {"id": "great_pvt", "label": "GREAT-PVT", "description": "PPP / RTK 定位"},
            {"id": "great_upd", "label": "GREAT-UPD", "description": "WL / EWL / NL 估计"},
        ],
        "variants": list(VARIANTS.values()),
        "execution_supported": False,
        "capability_note": "多程序配置支持 XML 导入、参数修改、输入上传与配置包导出；网页执行仍使用原有 PPPFLT 计划入口。",
    }


def fields_for(variant: str, task: str):
    fields = list(COMMON)
    if variant == "pvt_native":
        fields.extend(PVT)
        if task == "RTKFLT":
            fields.extend(RTK)
    else:
        fields.append(Field("bds_bias", "BDS 码偏差改正", "process/@bds_code_bias_corr", "boolean", group="UPD 设置"))
    for system in ("gps", "glo", "gal", "bds", "qzs"):
        fields.append(Field(f"{system}_band", f"{system.upper()} 频段", f"{system}/band", "bands", group="频段设置"))
        if variant != "upd_classic":
            fields.append(Field(f"{system}_freq", f"{system.upper()} 频率序号", f"{system}/freq", "bands", group="频段设置"))
    return fields


def required_roles(variant: str, task: str, values: dict):
    systems = values.get("systems", "").split()
    navigation = {"navigation"} if {"GLO", "BDS"}.intersection(systems) else set()
    if variant != "pvt_native":
        if task == "NL":
            return {"ambupd", "upd"} | navigation
        roles = {"observation", "ambflag", "bias"} | navigation
        if variant == "upd_if" and task == "EWL":
            roles.add("ambflag13")
        if task in {"EWL", "EWL_epoch"} and "GPS" in systems:
            roles.add("ifcb")
        return roles
    roles = {"observation", "navigation"}
    if task == "PPPFLT":
        roles |= {"orbit", "clock"}
        if values.get("ambiguity") == "SEARCH":
            roles.add("upd")
        if values.get("frequency", 2) >= 3 and "GPS" in systems:
            roles.add("ifcb")
    return roles
