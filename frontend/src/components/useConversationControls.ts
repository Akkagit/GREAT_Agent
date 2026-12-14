import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client'
import type { ConversationModel, ConversationSettings } from '../api/types'

export function useConversationControls() {
  const [models, setModels] = useState<ConversationModel[]>([])
  const [settings, setSettings] = useState<ConversationSettings>({ model_profile_id: 'default', analysis_depth: 'quick' })
  const [modelError, setModelError] = useState<string | null>(null)
  useEffect(() => {
    let disposed = false
    api.conversationModels().then(result => {
      if (!disposed) setModels(Array.isArray(result.items) ? result.items : [])
    }).catch(() => { if (!disposed) setModelError('模型列表读取失败') })
    return () => { disposed = true }
  }, [])
  const restore = useCallback((value?: ConversationSettings) => {
    setSettings(value ?? { model_profile_id: 'default', analysis_depth: 'quick' })
  }, [])
  return { models, settings, setSettings, restore, modelError }
}
