"""HTTP protocol negotiation must not weaken authentication or transport policy."""
import json

import httpx
import pytest

from great_agent.tools.mcp_service import MCPHTTP, MODERN_VERSION
from great_agent.tools.zotero import ToolError


def reply(request, result=None, *, error=None, status=200):
    payload = json.loads(request.content)
    return httpx.Response(status, json={"jsonrpc": "2.0", "id": payload["id"], **({"error": error} if error else {"result": result})})


def discovery(request):
    return reply(request, {"supportedVersions": [MODERN_VERSION], "capabilities": {"tools": {}}, "resultType": "complete"})


def test_modern_metadata_no_handshake_no_session_and_structured_output():
    seen = []
    output = {"type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]}
    def handle(request):
        body = json.loads(request.content)
        seen.append(body["method"])
        assert request.headers["MCP-Protocol-Version"] == MODERN_VERSION
        assert request.headers["Mcp-Method"] == body["method"]
        assert body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] == MODERN_VERSION
        assert "Mcp-Session-Id" not in request.headers
        if body["method"] == "server/discover":
            response = discovery(request)
            response.headers["Mcp-Session-Id"] = "must-not-be-replayed"
            return response
        if body["method"] == "tools/list":
            return reply(request, {"tools": [{"name": "search", "inputSchema": {"type": "object"}, "outputSchema": output, "annotations": {"readOnlyHint": True}}]})
        assert request.headers["Mcp-Name"] == "search"
        return reply(request, {"content": [{"type": "text", "text": "one"}], "structuredContent": {"count": 1}, "resultType": "complete"})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        result = client.call("search", {}, ["search"])
    assert seen == ["server/discover", "tools/list", "tools/call"]
    assert result["text"] == "one" and result["structuredContent"] == {"count": 1}
    assert result["outputSchema"] == output and result["annotations"]["readOnlyHint"]


@pytest.mark.parametrize("version", ["2025-11-25", "2025-06-18", "2025-03-26"])
def test_legacy_fallback_resets_modern_headers_and_preserves_session(version):
    seen = []
    def handle(request):
        body = json.loads(request.content)
        seen.append(body["method"])
        if body["method"] == "server/discover":
            return httpx.Response(400, text="initialize first")
        if body["method"] == "initialize":
            assert "Mcp-Method" not in request.headers
            assert "MCP-Protocol-Version" not in request.headers
            assert "_meta" not in body["params"]
            response = reply(request, {"protocolVersion": version})
            response.headers["Mcp-Session-Id"] = "legacy-private-session"
            return response
        assert request.headers["Mcp-Session-Id"] == "legacy-private-session"
        assert request.headers["MCP-Protocol-Version"] == version
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        return reply(request, {"tools": []})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        assert client.discover() == []
        assert client.protocol_version == version
    assert seen == ["server/discover", "initialize", "notifications/initialized", "tools/list"]


@pytest.mark.parametrize("status,error", [(400, {"code": -32020}), (400, {"code": -32021}),
                                          (404, {"code": -32601}), (401, None), (403, None), (500, None),
                                          (400, {"code": -32022, "data": {"supported": ["2099-01-01"]}})])
def test_modern_errors_authentication_and_server_failure_never_blindly_fall_back(status, error):
    seen = []
    def handle(request):
        seen.append(json.loads(request.content)["method"])
        return reply(request, error=error, status=status) if error else httpx.Response(status)
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ToolError):
            client.discover()
    assert seen == ["server/discover"]


def test_explicit_legacy_version_advertisement_negotiates_once():
    seen = []
    def handle(request):
        body = json.loads(request.content)
        seen.append(body["method"])
        if body["method"] == "server/discover":
            return reply(request, error={"code": -32022, "data": {"supported": ["2025-06-18"]}}, status=400)
        if body["method"] == "initialize":
            assert body["params"]["protocolVersion"] == "2025-06-18"
            return reply(request, {"protocolVersion": "2025-06-18"})
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        return reply(request, {"tools": []})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        assert client.discover() == []
    assert seen.count("initialize") == 1


def test_tools_pagination_and_repeated_cursor_rejected():
    pages = []
    def handle(request):
        body = json.loads(request.content)
        if body["method"] == "server/discover":
            return discovery(request)
        cursor = body["params"].get("cursor")
        pages.append(cursor)
        return reply(request, {"tools": [{"name": "first" if not cursor else "second", "inputSchema": {}}], **({"nextCursor": "page2"} if not cursor else {})})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        assert [tool["name"] for tool in client.discover()] == ["first", "second"]
    assert pages == [None, "page2"]
    def repeated(request):
        if json.loads(request.content)["method"] == "server/discover":
            return discovery(request)
        return reply(request, {"tools": [], "nextCursor": "again"})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(repeated)) as client:
        with pytest.raises(ToolError, match="游标"):
            client.discover()


def test_tools_total_limit_is_across_pages():
    def handle(request):
        body = json.loads(request.content)
        if body["method"] == "server/discover":
            return discovery(request)
        page = int(body["params"].get("cursor", "0"))
        return reply(request, {"tools": [{"name": f"tool{page}-{index}", "inputSchema": {}} for index in range(101)], "nextCursor": str(page + 1)})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ToolError, match="超过限制"):
            client.discover()


@pytest.mark.parametrize("structured", [None, {"count": "wrong"}])
def test_output_schema_missing_or_invalid_result_is_rejected(structured):
    def handle(request):
        method = json.loads(request.content)["method"]
        if method == "server/discover":
            return discovery(request)
        if method == "tools/list":
            return reply(request, {"tools": [{"name": "search", "inputSchema": {}, "outputSchema": {"type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]}}]})
        return reply(request, {"content": [], **({"structuredContent": structured} if structured is not None else {})})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ToolError) as error:
            client.call("search", {}, ["search"])
    assert error.value.code == "MCP_SCHEMA_MISMATCH"


def test_schema_external_reference_never_fetches_network():
    requests = []
    def handle(request):
        requests.append(str(request.url))
        if json.loads(request.content)["method"] == "server/discover":
            return discovery(request)
        return reply(request, {"tools": [{"name": "search", "inputSchema": {"$ref": "http://169.254.169.254/secret"}}]})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ToolError) as error:
            client.discover()
    assert error.value.code == "MCP_INVALID_SCHEMA"
    assert requests == ["https://example.com/mcp"] * 2


def test_header_annotations_safe_encoding_and_invalid_tool_exclusion():
    def handle(request):
        body = json.loads(request.content)
        if body["method"] == "server/discover":
            return discovery(request)
        if body["method"] == "tools/list":
            return reply(request, {"tools": [
                {"name": "bad", "inputSchema": {"type": "object", "properties": {"q": {"type": "string", "x-mcp-header": "bad\r\nHeader"}}}},
                {"name": "search", "inputSchema": {"type": "object", "properties": {"q": {"type": "string", "x-mcp-header": "Query"}}}},
            ]})
        assert request.headers["Mcp-Param-Query"].startswith("=?base64?")
        assert "\n" not in request.headers["Mcp-Param-Query"]
        return reply(request, {"content": [{"type": "text", "text": "ok"}]})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        assert [tool["name"] for tool in client.discover()] == ["search"]
        assert client.call("search", {"q": "中文\nvalue"}, ["search"])["text"] == "ok"
        assert client.rejected_tools == [{"name": "bad", "code": "INVALID_PARAMETER_HEADER"}]


def test_modern_input_required_result_is_not_published_as_success():
    def handle(request):
        method = json.loads(request.content)["method"]
        if method == "server/discover":
            return discovery(request)
        if method == "tools/list":
            return reply(request, {"tools": [{"name": "search", "inputSchema": {}}]})
        return reply(request, {"resultType": "input_required", "inputRequests": {"login": {"method": "elicitation/create"}}})
    with MCPHTTP("https://example.com/mcp", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ToolError) as error:
            client.call("search", {}, ["search"])
    assert error.value.code == "MCP_UNSUPPORTED_CAPABILITY"
