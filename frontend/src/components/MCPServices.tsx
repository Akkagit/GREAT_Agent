import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Checkbox, Input, Popconfirm, Select } from 'antd'
import { extensionsApi, type MCPService, type MCPTool } from '../api/toolExtensions'
import { toolError } from '../api/tools'
import './ZoteroTools.css'

export function MCPServices({ manage = false }: { manage?: boolean }) {
  const [items, setItems] = useState<MCPService[]>([]), [admin, setAdmin] = useState(false)
  const [connection, setConnection] = useState(''), [tools, setTools] = useState<MCPTool[]>([]), [allowed, setAllowed] = useState<string[]>([])
  const [tool, setTool] = useState(''), [args, setArgs] = useState('{}'), [result, setResult] = useState('')
  const [name, setName] = useState(''), [endpoint, setEndpoint] = useState(''), [token, setToken] = useState(''), [local, setLocal] = useState(false)
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), lock = useRef(false)
  const alive = useRef(true)
  async function refresh() {
    const value = await extensionsApi.mcpList()
    if (alive.current) { setItems(value.items); setAdmin(value.can_manage) }
  }
  useEffect(() => { alive.current = true; void refresh().catch(e => { if (alive.current) setError(toolError(e)) }); return () => { alive.current = false } }, [])
  async function run(action: () => Promise<void>) {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try { await action() } catch (e) { if (alive.current) setError(toolError(e)) } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  const current = items.find(i => i.id === connection)
  const selected = tools.find(t => t.name === tool)
  return <section className="zotero-tools" aria-label="MCP 工具服务" aria-busy={busy}>
    <h2>MCP 工具服务</h2>
    {error && <Alert type="error" title={error} role="alert" />}
    <Select aria-label="MCP 连接" virtual={false} disabled={busy} value={connection || undefined} placeholder="选择 MCP 服务" options={items.map(i => ({ value: i.id, label: i.name + (i.enabled ? '' : '（已停用）') }))} onChange={value => { setConnection(value); setTools([]); setTool(''); setAllowed(items.find(i => i.id === value)?.allowed ?? []); setResult('') }} />
    <div className="zotero-actions"><Button disabled={busy || !current?.enabled} onClick={() => void run(async () => { const value = await extensionsApi.mcpDiscover(connection); if (alive.current) { setTools(value.items); setAllowed(value.allowed); setTool('') } })}>发现工具</Button>
      <Button disabled={busy} onClick={() => void run(refresh)}>刷新服务</Button>
      {manage && admin && current && <><Button disabled={busy} onClick={() => void run(async () => { await extensionsApi.mcpUpdate(connection, current.allowed, !current.enabled); await refresh() })}>{current.enabled ? '停用服务' : '启用服务'}</Button><Popconfirm title="移除 MCP 连接？" okText="移除" cancelText="取消" onConfirm={() => run(async () => { await extensionsApi.mcpRemove(connection); setConnection(''); setTools([]); await refresh() })}><Button danger disabled={busy}>移除服务</Button></Popconfirm></>}
    </div>
    {manage && admin && tools.length > 0 && <><p>只勾选已核对的读取工具；工具描述不会自动授予权限。</p><Checkbox.Group value={allowed} onChange={v => setAllowed(v as string[])} options={tools.map(t => ({ label: t.name, value: t.name }))} disabled={busy} /><Button disabled={busy} onClick={() => void run(async () => { await extensionsApi.mcpUpdate(connection, allowed, true); await refresh() })}>保存工具允许列表</Button></>}
    {tools.length > 0 && <><Select virtual={false} aria-label="MCP 工具" disabled={busy} value={tool || undefined} placeholder="选择已获允许的工具" options={tools.filter(t => current?.allowed.includes(t.name)).map(t => ({ value: t.name, label: t.name }))} onChange={v => { setTool(v); setArgs('{}'); setResult('') }} />
      {selected && <><p>{selected.description}</p><details><summary>参数格式</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(selected.inputSchema, null, 2)}</pre></details></>}
      <Input.TextArea aria-label="MCP 工具参数" value={args} rows={4} disabled={busy} maxLength={12000} onChange={e => setArgs(e.target.value)} />
      <Button disabled={!tool || busy} onClick={() => void run(async () => { const value: unknown = JSON.parse(args); if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('参数必须是 JSON 对象。'); const response = await extensionsApi.mcpCall(connection, tool, value as Record<string, unknown>); if (alive.current) setResult(response.notice + (response.truncated ? '（结果已截取）' : '') + '\n\n' + response.text) })}>调用读取工具</Button>
    </>}
    {result && <pre aria-label="MCP 工具结果" style={{ whiteSpace: 'pre-wrap', maxHeight: 450, overflow: 'auto', overflowWrap: 'anywhere' }}>{result}</pre>}
    {!items.length && <p>请在“技能管理 → 连接中心 → 其他连接方式”中配置远程 MCP 服务。</p>}
    {manage && admin && <form className="zotero-form" onSubmit={event => { event.preventDefault(); void run(async () => { await extensionsApi.mcpCreate({ name, endpoint, token, allow_loopback: local, allowed: [] }); setToken(''); setName(''); setEndpoint(''); await refresh() }) }}>
      <h3>添加 HTTP MCP 服务</h3><label>服务名称<Input aria-label="MCP 服务名称" required value={name} disabled={busy} maxLength={100} onChange={e => setName(e.target.value)} /></label>
      <label>服务地址<Input aria-label="MCP 服务地址" required value={endpoint} disabled={busy} placeholder="https://service.example/mcp" onChange={e => setEndpoint(e.target.value)} /></label>
      <label>访问令牌<Input.Password aria-label="MCP 访问令牌" autoComplete="off" value={token} disabled={busy} onChange={e => setToken(e.target.value)} /></label>
      <Checkbox checked={local} disabled={busy} onChange={e => setLocal(e.target.checked)}>允许服务器本机回环地址</Checkbox>
      <Button htmlType="submit" type="primary" disabled={busy || !name.trim() || !endpoint.trim()}>保存 MCP 服务</Button>
    </form>}
  </section>
}
