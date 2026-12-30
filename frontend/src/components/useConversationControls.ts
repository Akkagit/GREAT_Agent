import { cloudModelSelection, useCloudModelRefresh } from './cloudModelSelection'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { ConversationModel, ConversationSettings } from '../api/types'

export function useConversationControls() {
  const [models, setModels] = useState<ConversationModel[]>([])
  const [settings, setSettings] = useState<ConversationSettings>({ model_profile_id: 'default', analysis_depth: 'quick' })
  const [enabled, setEnabled] = useState<boolean>()
  const [modelLoading, setModelLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const sequence = useRef(0)
  const refresh = useCallback(() => {
    const current = ++sequence.current
    api.conversationModels().then(result => {
      if (sequence.current !== current) return
      setModels(Array.isArray(result.items) ? result.items : [])
      setEnabled(result.service_enabled)
      setError(null)
    }).catch(() => { if (sequence.current === current) setError('模型列表读取失败，请刷新重试。') })
      .finally(() => { if (sequence.current === current) setModelLoading(false) })
  }, [])
  useEffect(() => { refresh() }, [refresh])
  useCloudModelRefresh(refresh)
  const { selected, warning } = cloudModelSelection(models, settings.model_profile_id, enabled)
  const restore = useCallback((value?: ConversationSettings) => {
    setSettings(value ?? { model_profile_id: 'default', analysis_depth: 'quick' })
  }, [])
  return { models, settings, setSettings, restore, selected, modelLoading, modelError: modelLoading ? null : error ?? warning }
}
