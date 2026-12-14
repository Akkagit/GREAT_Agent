import { useId, useRef, useState, type ReactNode } from 'react'
import { Alert, Button, Input, Modal } from 'antd'
import './RenameTitleButton.css'

interface Props {
  label: string
  title: string
  onSave: (title: string) => Promise<void>
  fieldLabel?: string
  original?: { label: string; title: string }
  renderTrigger?: (open: () => void) => ReactNode
}

export function RenameTitleButton({
  label, title, onSave, fieldLabel = '新名称', original, renderTrigger,
}: Props) {
  const inputId = useId()
  const pending = useRef(false)
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const value = draft.trim()
  const invalid = [...value].length > 200 || /[\p{Cc}\p{Zl}\p{Zp}]/u.test(value)
  const action = '重命名' + label

  function show() {
    setDraft(title)
    setError('')
    setOpen(true)
  }

  async function save() {
    if (!value || invalid || pending.current) return
    pending.current = true
    setSaving(true)
    setError('')
    try {
      await onSave(value)
      setOpen(false)
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : ''
      setError(message ? '保存名称失败（' + message + '）' : '保存名称失败，请重试。')
    } finally {
      pending.current = false
      setSaving(false)
    }
  }

  return <>
    {renderTrigger ? renderTrigger(show) :
      <Button size="small" type="text" aria-label={action} onClick={show}>重命名</Button>}
    <Modal title={action} centered={!!original} width={original ? 424 : undefined}
      open={open} destroyOnHidden okText="保存" cancelText="取消"
      confirmLoading={saving} okButtonProps={{ 'aria-label': '保存名称', disabled: !value || invalid, autoInsertSpace: !original }}
      cancelButtonProps={{ disabled: saving, autoInsertSpace: !original }}
      closable={!saving} keyboard={!saving} mask={{ closable: !saving }}
      onCancel={() => { if (!pending.current) setOpen(false) }} onOk={() => void save()}>
      <label className="rename-title-field" htmlFor={inputId}>{fieldLabel}
        <Input id={inputId} autoFocus value={draft} disabled={saving} status={invalid ? 'error' : undefined}
          onChange={event => { setDraft(event.target.value); setError('') }}
          onPressEnter={event => {
            if (!event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) void save()
          }} />
      </label>
      {original && <div className="rename-title-original">
        <div><strong>{original.label}</strong><span>只读</span></div>
        <p>{original.title}</p>
      </div>}
      {invalid && <Alert type="error" role="alert" title="请输入 1–200 个字符的单行名称。" />}
      {error && <Alert type="error" role="alert" title={error} />}
    </Modal>
  </>
}
