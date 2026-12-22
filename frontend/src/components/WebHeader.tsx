import { useState } from 'react'
import { Button, Modal } from 'antd'
import { desktop } from '../desktopRelease'
import { SkillIcon } from './SkillIcon'
import './WebHeader.css'

export function WebBrand() {
  return <a className="web-brand" href="/" aria-label="GREAT Assistant 官网">
    <span className="great-mark" />
    <span className="great-name"><span />Assistant</span>
  </a>
}

export function WorkspaceIcon({ name }: { name: 'research' | 'knowledge' }) {
  return <svg aria-hidden="true" width="19" height="19" viewBox="0 0 24 24"
    stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" fill="none">
    {name === 'research'
      ? <path d="m3 12 13-7 3 7-14 4-2-4ZM2 13l-1 .5m15-9 2-1 4 9-2 1M7 10l2 5m2 0-3 7m5-7 3 7" />
      : <path d="M12 6Q8 3 2 4v15q6-1 10 2 4-3 10-2V4q-6-1-10 2v15M6 8h2m-2 4h2m8-4h2m-2 4h2" />}
  </svg>
}

export function DesktopDownload() {
  const [open, setOpen] = useState(false)
  const [copied, setCopied] = useState(false)
  async function copyLink() {
    const url = new URL(desktop.download, window.location.origin).href
    try {
      await navigator.clipboard.writeText(url)
      setCopied(true)
    } catch {
      window.prompt('复制链接，在 Windows 电脑上打开', url)
    }
  }
  return <>
    <Button className="web-download" aria-label="下载桌面版" aria-haspopup="dialog" icon={<SkillIcon name="download" />}
      onClick={() => { setOpen(true); setCopied(false) }}>下载桌面版</Button>
    <Modal className="web-download-dialog" open={open} centered footer={null} width={476}
      title="下载桌面版" onCancel={() => setOpen(false)}>
      <p>适用于 Windows x64，已包含 Python 运行环境。安装时无需联网，首次使用请联网登录 GREAT 账号。</p>
      <div className="web-download-links">
        <Button type="primary" size="large" href={desktop.download} icon={<SkillIcon name="download" />}>下载 Windows 版</Button>
        <Button size="large" href="/#guide" target="_blank" rel="noreferrer">安装指南</Button>
      </div>
      <p>{desktop.label}　·　{desktop.size}</p>
      <div className="web-download-links">
        <a href={desktop.notes} target="_blank" rel="noreferrer">GitHub 版本说明</a>
        <a href={desktop.checksum}>SHA-256 校验</a>
        <Button type="link" onClick={() => void copyLink()}>{copied ? '链接已复制' : '复制下载链接'}</Button>
      </div>
    </Modal>
  </>
}
