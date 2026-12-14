import { useCallback, useState } from 'react'
import type { RenamedTitle } from '../api/types'

export function useTitleEdits() {
  // Preserve confirmed edits when a conversation turn or an earlier read returns late.
  const [titles, setTitles] = useState<ReadonlyMap<string, string>>(() => new Map())
  const rememberTitle = useCallback(({ id, custom_title }: RenamedTitle) => {
    setTitles(current => new Map(current).set(id, custom_title))
  }, [])
  return { titles, rememberTitle }
}
