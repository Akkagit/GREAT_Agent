import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Input, Select } from 'antd'
import { toolsApi, toolError, type ToolConnection } from '../api/tools'

export function ZoteroConnectionSetup({ backend, onCancel, onComplete }: {
  backend: 'local' | 'web'; onCancel: () => void; onComplete: () => void
}) {
  const local = backend === 'local'
  const [step, setStep] = useState(0)
  const [name, setName] = useState(local ? '网站服务器 Zotero' : 'Zotero 云端')
  const [library, setLibrary] = useState(local ? '0' : '')
  const [libraryType, setLibraryType] = useState<'users' | 'groups'>('users')
  const [scope, setScope] = useState(''), [roots, setRoots] = useState(''), [apiKey, setApiKey] = useState('')
  const [saved, setSaved] = useState<ToolConnection | null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [passed, setPassed] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const alive = useRef(true), lock = useRef(false)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  async function connect() {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    let connection = saved
    try {
      connection ??= await toolsApi.create({ name: name.trim(), backend, library_type: libraryType,
        library_id: library.trim(), collection_key: scope.trim(), roots: local ? roots.split(/\r?\n/).map(row => row.trim()).filter(Boolean) : [], api_key: local ? '' : apiKey.trim() })
      if (!alive.current) return
      setSaved(connection); setApiKey(''); setStep(2)
      const result = await toolsApi.test(connection.id)
      if (result.status !== 'connected') throw new Error('Zotero 尚未通过连接检测，请检查配置后重试。')
      if (alive.current) setPassed(true)
    } catch (e) {
      if (alive.current) {
        if (!connection && e instanceof TypeError) { setUncertain(true); setApiKey(''); setStep(2) }
        else setError(toolError(e))
      }
    }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <section className="zotero-setup" aria-label={local ? '网站服务器连接向导' : '云端连接向导'}>
    <header className="zotero-wizard-heading"><div><span className="zotero-eyebrow">{local ? '网站服务器' : 'Zotero 云端'}</span><h3>{local ? '连接网站服务器上的 Zotero' : '连接 Zotero 云端资料'}</h3></div><Button onClick={onCancel} aria-label="取消向导">取消</Button></header>
    <ol className="zotero-steps" aria-label="连接步骤">{['确认位置', '填写配置', '检测连接'].map((label, index) => <li key={label} aria-current={step === index ? 'step' : undefined} className={step > index ? 'is-complete' : ''}><span>{index + 1}</span>{label}</li>)}</ol>
    {step === 0 && <div className="zotero-step-content"><h4>读取哪里的文献？</h4>
      <p>{local ? '运行 GREAT 网站后台的电脑上的 Zotero。换一台电脑打开网页，读取位置仍是网站服务器。' : '只读取已同步到 Zotero 云端的文献资料；没有同步的本地文件不会出现在这里。'}</p>
      <dl className="zotero-facts"><div><dt>首次需要</dt><dd>{local ? '在服务器打开 Zotero、允许本地通信，并确认附件目录。' : '在 Zotero 账号创建专用 API 密钥，确认用户 ID 或群组 ID。'}</dd></div><div><dt>日常使用</dt><dd>{local ? '服务器上的 Zotero 保持运行；你的浏览器电脑无需运行 Zotero。' : '无需保持电脑上的 Zotero 运行；可下载的 PDF 取决于云端是否已有附件。'}</dd></div></dl>
      {local ? <p>在服务器的 Zotero“设置 → 高级”开启“允许其他应用程序与 Zotero 通信”。</p> : <a href="https://www.zotero.org/settings/keys" target="_blank" rel="noreferrer">打开 Zotero，创建密钥并查看用户 ID ↗</a>}
      <footer className="zotero-wizard-actions"><Button type="primary" onClick={() => setStep(1)}>继续配置</Button></footer></div>}
    {step === 1 && <form className="zotero-form" onSubmit={e => { e.preventDefault(); void connect() }}>
      <label>连接名称<Input aria-label="连接名称" disabled={busy} value={name} onChange={e => setName(e.target.value)} maxLength={100} required /></label>
      <div className="zotero-form-pair"><label>文献库类型<Select aria-label="文献库类型" virtual={false} value={libraryType} disabled={busy} onChange={setLibraryType} options={[{ value: 'users', label: '个人库' }, { value: 'groups', label: '群组库' }]} /></label><label>文献库 ID<Input aria-label="文献库 ID" disabled={busy} value={library} onChange={e => setLibrary(e.target.value)} maxLength={20} required /></label></div>
      {!local && <p className="zotero-field-note">个人库填写 API 密钥页面显示的用户 ID；群组库填写 Zotero 群组网址中的数字 ID。</p>}
      {!local && <label>专用 API 密钥<Input.Password aria-label="Zotero API 密钥" disabled={busy} value={apiKey} onChange={e => setApiKey(e.target.value)} autoComplete="off" required maxLength={256} /><span className="zotero-field-note">允许读取所选文献库；本向导不会开启报告写回。</span></label>}
      {local && <label>服务器附件目录<Input.TextArea aria-label="服务器附件目录" disabled={busy} value={roots} onChange={e => setRoots(e.target.value)} rows={2} placeholder="服务器上的 Zotero/storage 或链接附件目录，每行一个" /><span className="zotero-field-note">导入 PDF 时需要；留空可先检测书目连接。</span></label>}
      <details><summary>限定读取范围（可选）</summary><label>限定分类<Input aria-label="限定分类" disabled={busy} value={scope} onChange={e => setScope(e.target.value.toUpperCase())} maxLength={8} placeholder="8 位分类 key，留空读取所选库" /></label></details>
      {error && <Alert role="alert" type="error" title={error} />}
      <footer className="zotero-wizard-actions"><Button disabled={busy} onClick={() => setStep(0)}>上一步</Button><Button type="primary" loading={busy} htmlType="submit" disabled={!name.trim() || !/^\d{1,20}$/.test(library.trim()) || (scope !== '' && !/^[A-Z0-9]{8}$/.test(scope)) || (!local && !apiKey.trim())}>保存并检测</Button></footer></form>}
    {step === 2 && <div className="zotero-step-content">{uncertain ? <><h4>保存结果尚未确认</h4><p>网络中断，连接可能已经保存。请先返回连接列表查看“{name}”，再决定是否重新添加。</p><footer className="zotero-wizard-actions"><Button type="primary" onClick={onCancel}>返回连接列表</Button></footer></> : passed ? <><div className="zotero-success-mark" aria-hidden="true">✓</div><h4>连接已就绪</h4><p>{name} · {local ? '网站服务器' : 'Zotero 云端'}</p><p>前往“文献知识库 → 文档与解析 → Zotero”，选择此连接浏览并导入文献。</p>{local && <p>新建文献库时，也可在“本地 Zotero”中选择此连接。</p>}<footer className="zotero-wizard-actions"><Button type="primary" onClick={onComplete}>完成</Button></footer></>
      : <><h4>{busy ? '正在检测 Zotero…' : '配置已保存，连接尚未通过检测'}</h4><p>检测将确认指定文献库是否可以读取。</p>{error && <Alert role="alert" type="error" title={error} />}<footer className="zotero-wizard-actions"><Button type="primary" loading={busy} disabled={busy} onClick={() => void connect()}>重新检测</Button><Button disabled={busy} onClick={onCancel}>返回连接列表</Button></footer><p className="zotero-field-note">已保存的连接保留在列表中；配置有误时，可移除后重新添加。</p></>}</div>}
  </section>
}
