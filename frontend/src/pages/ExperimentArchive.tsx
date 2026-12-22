import { useEffect, useState } from 'react'
import { Alert, Button, Select, Spin } from 'antd'
import { api } from '../api/client'
import type { ResearchMaterial } from '../api/research'
import type { ExperimentSummary, MonitorTask, ResultFile } from '../api/types'
import './ExperimentArchive.css'

interface Props {
  experimentId: string | null
  fromConfiguration: boolean
  onSelect: (id: string | null) => void
  onResearch: (material: Extract<ResearchMaterial, { kind: 'experiment' }>) => void
}

function title(item: ExperimentSummary) {
  return item.custom_title || item.spec.date_segments.map(segment =>
    segment.year + ' / DOY ' + segment.start_doy + (segment.end_doy !== segment.start_doy ? '–' + segment.end_doy : '')
  ).join('、') || item.id
}

// No event stream, solver controls or draft creation in the archive. Use the
// existing authorized snapshot and original file endpoints on demand.
export function ExperimentArchive({ experimentId, fromConfiguration, onSelect, onResearch }: Props) {
  const [items, setItems] = useState<ExperimentSummary[]>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let active = true
    api.listExperiments().then(list => { if (active) setItems(list) })
      .catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [])
  const item = items?.find(entry => entry.id === experimentId)
  return <main className="experiment-archive">
    <section>
      <h1>历史实验归档</h1>
      <p>在这里查阅并下载原有实验结果。新建实验、配置参数和运行解算请使用桌面版。</p>
      {fromConfiguration && <Alert type="info" title="原配置链接已停用。请在桌面版中导入算例 XML 并设置本机运行环境。" />}
      {failed ? <Alert type="error" role="alert" title="无法读取实验归档，请稍后刷新重试。" /> :
        !items ? <Spin /> : !items.length ? <p>暂无历史实验。</p> :
        <Select aria-label="选择历史实验" allowClear showSearch={{ optionFilterProp: 'label' }}
          placeholder="选择历史实验" value={item?.id} onChange={id => onSelect(id ?? null)}
          options={items.map(entry => ({ value: entry.id, label: title(entry) + ' · ' + entry.id }))} />}
      {items?.length && experimentId && !item ? <p role="status">未找到这条实验记录，请重新选择。</p> : null}
      {item && <>
        <h2>{title(item)}</h2>
        <p>{item.spec.stations.length} 个测站 · {item.spec.scenario.frequency} · 已完成 {item.succeeded_count} / {item.task_count} 个日任务</p>
        {item.task_count ? <ArchiveTasks key={item.id} id={item.id} onResearch={onResearch} /> : <p>这条记录尚无运行结果。</p>}
      </>}
    </section>
  </main>
}

function ArchiveTasks({ id, onResearch }: { id: string; onResearch: Props['onResearch'] }) {
  const [tasks, setTasks] = useState<MonitorTask[]>()
  const [failed, setFailed] = useState(false)
  const [selection, setSelection] = useState<string>()
  useEffect(() => {
    const controller = new AbortController()
    api.getExperimentMonitor(id, controller.signal)
      .then(snapshot => { if (!controller.signal.aborted) setTasks(snapshot.tasks) })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [id])
  if (failed) return <Alert role="alert" type="error" title="无法读取日任务记录。" />
  if (!tasks) return <Spin />
  const choices = tasks.flatMap(task => [...task.attempts].reverse().map(attempt => ({
    label: task.year + ' / DOY ' + task.doy + ' · ' + (attempt.custom_title || '第 ' + attempt.number + ' 次运行'),
    value: attempt.id, task: task.id,
  })))
  const selected = choices.find(choice => choice.value === selection) ?? choices[0]
  if (!selected) return <p>暂无运行记录。</p>
  return <>
    <div className="archive-actions">
      <Select aria-label="选择运行记录" value={selected.value} options={choices} onChange={setSelection} />
      <Button onClick={() => onResearch({ kind: 'experiment', experiment_id: id,
        task_id: selected.task, attempt_id: selected.value, role: 'baseline' })}>带入科研分析</Button>
    </div>
    <ArchiveFiles key={selected.value} task={selected.task} attempt={selected.value} />
  </>
}

function ArchiveFiles({ task, attempt }: {task: string; attempt: string}) {
  const [files, setFiles] = useState<ResultFile[]>()
  const [failed, setFailed] = useState(false)
  const [xml, setXml] = useState<string>()
  const [xmlFailed, setXmlFailed] = useState(false)
  useEffect(() => {
    let active = true
    let url: string | undefined
    api.getTaskResults(task, attempt).then(results => { if (active) setFiles(results) })
      .catch(() => { if (active) setFailed(true) })
    api.getTaskXml(task, attempt).then(archive => {
      if (!active) return
      url = URL.createObjectURL(new Blob([archive.xml_content], { type: 'application/xml' }))
      setXml(url)
    }).catch(() => { if (active) setXmlFailed(true) })
    return () => { active = false; if (url) URL.revokeObjectURL(url) }
  }, [task, attempt])
  return <>
    <h2>归档文件</h2>
    {xml && <a download={'GREAT-' + attempt + '.xml'} href={xml}>下载归档 XML</a>}
    {xmlFailed && <p>该次运行的归档 XML 不可用。</p>}
    {failed ? <p role="alert">无法读取结果文件。</p> : !files ? <Spin /> : !files.length ? <p>暂无结果文件。</p> :
      <ul>{files.map(file => <li key={file.url}>
        <a href={file.url} download={file.filename}>{file.custom_title || file.filename}</a>
        <small>{file.size_bytes.toLocaleString()} B</small>
      </li>)}</ul>}
  </>
}
