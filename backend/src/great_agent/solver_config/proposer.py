from __future__ import annotations

import asyncio
import json

import httpx

from .xml_config import ConfigurationError
from great_agent.monitoring.usage import monitored_post


async def propose(settings, configuration, message, *, transport=None):
    if not settings.api_key.get_secret_value():
        raise ConfigurationError("模型尚未配置密钥，可以继续使用手动调整参数。")
    # Only supported, typed field values enter the prompt. XML comments, file
    # paths and unknown XML nodes cannot act as instructions or change a command.
    context = {"variant": configuration["variant"], "task": configuration["task"],
               "values": configuration["values"], "fields": configuration["fields"]}
    body = {"model": settings.name, "messages": [
        {"role": "system", "content": "你是 GREAT 实验参数编辑器。根据用户要求，只修改当前任务已提供的字段。"
         "不得更换程序、任务、路径或添加其他字段。保留没有要求修改的值。"
         '只返回 JSON 对象 {"changes": {"字段id": 新值}}。不确定或不支持时返回空 changes。'
         "数字和布尔值必须使用对应 JSON 类型。时间格式 YYYY-MM-DD HH:MM:SS。"},
        {"role": "system", "content": json.dumps(context, ensure_ascii=False)},
        {"role": "user", "content": message},
    ], "response_format": {"type": "json_object"}, "max_tokens": min(settings.max_tokens, 2048)}
    if settings.name.lower().startswith("glm") and settings.thinking:
        body["thinking"] = {"type": settings.thinking}
    try:
        async with asyncio.timeout(min(settings.request_timeout_seconds, 90)):
            async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(settings.read_timeout_seconds, connect=settings.connect_timeout_seconds)) as client:
                response = await monitored_post(client, str(settings.base_url).rstrip("/") + "/chat/completions",
                    headers={"Authorization": "Bearer " + settings.api_key.get_secret_value()}, json=body)
                await response.aread()
                response.raise_for_status()
                raw = response.json()
                choice = raw["choices"][0]
                if choice.get("finish_reason") == "length":
                    raise ConfigurationError("模型输出不完整，请缩小修改范围或使用手动调整。")
                content = choice["message"]["content"]
                if not isinstance(content, str) or len(content) > 32768:
                    raise ValueError("invalid response")
                result = json.loads(content)
                if not isinstance(result, dict) or set(result) != {"changes"} or not isinstance(result["changes"], dict) or len(result["changes"]) > 100:
                    raise ValueError("invalid changes")
                return result["changes"]
    except (asyncio.TimeoutError, httpx.TimeoutException) as error:
        raise ConfigurationError("模型响应超时，可以重试或手动修改参数。") from error
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as error:
        raise ConfigurationError("模型未返回有效的修改提案，可以重试或手动调整。") from error
