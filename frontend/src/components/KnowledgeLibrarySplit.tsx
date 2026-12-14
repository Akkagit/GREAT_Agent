import type { ReactNode } from 'react'
import { SidebarSplit } from './SidebarSplit'

export function KnowledgeLibrarySplit({ history, files }: { history: ReactNode; files: ReactNode }) {
  return <SidebarSplit storageKey="great:knowledge:history-percent" topLabel="对话历史" bottomLabel="文件库"
    topClassName="kw-history-wrap" bottomClassName="kw-files" top={history} bottom={files} />
}
