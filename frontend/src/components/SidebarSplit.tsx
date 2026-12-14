import { useId, useRef, useState, type PointerEvent, type ReactNode } from 'react'
import { Tooltip } from 'antd'
import './SidebarSplit.css'

interface Props {
  storageKey: string
  top: ReactNode
  bottom: ReactNode
  topLabel: string
  bottomLabel: string
  topClassName?: string
  bottomClassName?: string
}

const limits = { min: 15, max: 85, initial: 32 }

function clamp(value: number) {
  return Math.round(Math.max(limits.min, Math.min(limits.max, value)))
}

function readPercent(storageKey: string) {
  try {
    const value = Number(window.localStorage.getItem(storageKey) ?? NaN)
    if (Number.isFinite(value)) return clamp(value)
  } catch { /* Browser storage is optional. */ }
  return limits.initial
}

export function SidebarSplit({ storageKey, top, bottom, topLabel, bottomLabel, topClassName, bottomClassName }: Props) {
  const [percent, setPercent] = useState(() => readPercent(storageKey))
  const panes = useRef<HTMLDivElement>(null)
  const topId = useId()
  const drag = useRef<{ pointer: number; offset: number; percent: number } | null>(null)

  function store(value: number) {
    try { window.localStorage.setItem(storageKey, String(value)) }
    catch { /* Keep the working split in memory. */ }
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const active = drag.current
    const bounds = panes.current?.getBoundingClientRect()
    if (!active || active.pointer !== event.pointerId || !bounds) return
    const height = bounds.height - event.currentTarget.offsetHeight
    if (height <= 0) return
    active.percent = clamp((event.clientY - bounds.top - active.offset) / height * 100)
    setPercent(active.percent)
  }

  function finish(event: PointerEvent<HTMLDivElement>) {
    if (drag.current?.pointer !== event.pointerId) return
    store(drag.current.percent)
    drag.current = null
  }

  return <div ref={panes} className="sidebar-split"
    style={{ gridTemplateRows: 'minmax(0, ' + percent + 'fr) 18px minmax(0, ' + (100 - percent) + 'fr)' }}>
    <div id={topId} className={['sidebar-split-panel', topClassName].filter(Boolean).join(' ')}>{top}</div>
    <Tooltip title={'上下拖动调整' + bottomLabel + '高度'} placement="top">
      <div className="sidebar-split-divider" role="separator" tabIndex={0}
        aria-label={'调整' + topLabel + '与' + bottomLabel + '高度'} aria-orientation="horizontal" aria-controls={topId}
        aria-valuemin={limits.min} aria-valuemax={limits.max} aria-valuenow={percent}
        aria-valuetext={topLabel + '占 ' + percent + '%'}
        onPointerDown={event => {
          if (event.button !== 0 || drag.current) return
          drag.current = {
            pointer: event.pointerId, percent,
            offset: event.clientY - event.currentTarget.getBoundingClientRect().top,
          }
          event.currentTarget.setPointerCapture(event.pointerId)
        }}
        onPointerMove={move} onPointerUp={finish} onPointerCancel={finish} onLostPointerCapture={finish}
        onKeyDown={event => {
          const positions: Record<string, number> = {
            ArrowUp: percent - 3, ArrowDown: percent + 3, Home: limits.min, End: limits.max,
          }
          if (!Object.hasOwn(positions, event.key)) return
          event.preventDefault()
          const next = clamp(positions[event.key])
          setPercent(next)
          store(next)
        }}>
        <span className="sidebar-split-grip" aria-hidden="true">•••</span>
      </div>
    </Tooltip>
    <section className={['sidebar-split-panel', bottomClassName].filter(Boolean).join(' ')} aria-label={bottomLabel}>{bottom}</section>
  </div>
}
