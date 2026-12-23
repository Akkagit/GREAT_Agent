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
      <p>商店版由 Microsoft Store 管理更新，普通版可离线安装。两种版本均适用于 Windows x64，内置 Python，首次使用需联网登录。</p>
      <div className="web-download-options">
        <Button type="primary" size="large" href={desktop.store} target="_blank" rel="noopener noreferrer">
          Microsoft Store<span className="web-store-tag">推荐</span>
        </Button>
        <Button size="large" href={desktop.download} icon={<SkillIcon name="download" />}>下载普通版</Button>
      </div>
      <p>普通版 EXE · {desktop.label} · {desktop.size}</p>
      <div className="web-download-links">
        <a href="/#guide" target="_blank" rel="noreferrer">安装指南</a>
        <a href={desktop.notes} target="_blank" rel="noreferrer">GitHub 版本说明</a>
        <a href={desktop.checksum}>SHA-256 校验</a>
        <Button type="link" onClick={() => void copyLink()}>{copied ? '链接已复制' : '复制 EXE 链接'}</Button>
      </div>
    </Modal>
  </>
}
