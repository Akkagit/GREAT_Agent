import { useEffect, useState } from 'react'
import { Alert, Button, Select, Table, Tag } from 'antd'
import './AdminUsage.css'
import { AdminModels } from './AdminModels'

type Summary = { requests:number; input_tokens:number|null; output_tokens:number|null; cache_ratio:number|null; p95_ms:number|null; p95_first_ms:number|null; avg_first_ms:number|null; success_rate:number|null; usage_known:number }
type Point = Summary & {date:string}
type Call = {id:string;started:string;account:string|null;source?:'web'|'desktop'|null;module:string;model:string;skills:{id:string;name:string}[];input_tokens:number|null;output_tokens:number|null;cached_tokens:number|null;first_ms:number|null;elapsed_ms:number|null;status:string;run_id:string|null;conversation_id:string|null;provider:string}
type Data = {summary:Summary;trend:Point[];items:Call[];total:number;options:{accounts:string[];models:string[];skills:{id:string;name:string}[]};groups:Record<'account'|'model',(Summary & {name:string})[]>}
const modules:Record<string,string> = {workbench:'实验工作台',knowledge:'文献知识库',research:'科研分析'}
const labels:Record<string,string> = {running:'进行中',succeeded:'成功',timeout:'超时',cancelled:'已取消',failed:'失败',truncated:'输出截断',historical:'历史记录',unknown:'结果未知'}
const dateString = (d:Date) => new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(d)
const number = (n:number|null|undefined) => n == null ? '未知' : n.toLocaleString('zh-CN',{maximumFractionDigits:0})
const compact = (n:number|null|undefined) => n == null ? '未知' : n>=1e6 ? `${(n/1e6).toFixed(2)}M` : n>=1e3 ? `${(n/1e3).toFixed(1)}K` : number(n)
const seconds = (n:number|null|undefined) => n == null ? '未知' : `${(n/1000).toFixed(1)} s`
const percent = (n:number|null|undefined) => n == null ? '未知' : `${(n*100).toFixed(1)}%`

function UsageChart({points,latency=false}:{points:Point[];latency?:boolean}) {
  const fields = latency ? ['avg_first_ms','p95_ms'] as const : ['input_tokens','output_tokens'] as const
  const max = Math.max(1,...points.flatMap(p=>fields.map(f=>p[f]??0)))
  const x = (i:number) => 60+(i+.5)*680/Math.max(1,points.length)
  const y = (v:number) => 230-v/max*180
  return <svg viewBox="0 0 780 280" role="img" aria-label={latency?'响应时延图':'Token用量图'}>
    {[0,.25,.5,.75,1].map(v=><g key={v}><line x1="52" y1={y(max*v)} x2="748" y2={y(max*v)} stroke="#e4eaf3"/><text x="45" y={y(max*v)+4} textAnchor="end">{latency?seconds(max*v):compact(max*v)}</text></g>)}
    {fields.map((field,k)=>latency ? <g key={field}>{points.map((p,i)=>p[field]!=null && <circle key={i} cx={x(i)} cy={y(p[field]!)} r="3" fill={k?'#18a99b':'#2d48df'}/>)}{points.slice(1).map((p,i)=>p[field]!=null&&points[i][field]!=null&&<line key={i} x1={x(i)} y1={y(points[i][field]!)} x2={x(i+1)} y2={y(p[field]!)} stroke={k?'#18a99b':'#2d48df'} strokeWidth="2"/>)}</g> : <g key={field}>{points.map((p,i)=>p[field]!=null&&<rect key={i} x={x(i)+(k?2:-16)} y={y(p[field]!)} width={Math.min(14,260/Math.max(points.length,1))} height={230-y(p[field]!)} rx="2" fill={k?'#8edfe6':'#2d48df'}/>)}</g>)}
    {points.map((p,i)=>(i%Math.max(1,Math.ceil(points.length/7))===0)&&<text key={p.date} x={x(i)} y="255" textAnchor="middle">{p.date.slice(5)}</text>)}
    {!points.length&&<text x="400" y="130" textAnchor="middle">暂无调用数据</text>}
  </svg>
}

type AdminPage = 'usage' | 'models'
export function AdminUsage({onBack, page: activePage='usage', onPage}:{onBack:()=>void; page?:AdminPage; onPage?:(page:AdminPage)=>void}) {
  const models = activePage === 'models'
  const [section,setSection]=useState('调用概览')
  const [start,setStart]=useState(()=>dateString(new Date(Date.now()-6*86400000)))
  const [end,setEnd]=useState(()=>dateString(new Date()))
  const [module,setModule]=useState(''),[account,setAccount]=useState(''),[model,setModel]=useState(''),[skill,setSkill]=useState('')
  const [interval,setInterval]=useState('day'),[page,setPage]=useState(1),[revision,setRevision]=useState(0)
  const [data,setData]=useState<Data|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(true)
  const params = new URLSearchParams({start,end,module,account,model,skill,interval,page:String(page),size:'20'}).toString()
  useEffect(()=>{
    if (models) return
    const controller=new AbortController()
    let active=true
    const timer=window.setTimeout(()=>controller.abort(),15000)
    // Fetch lifecycle is synchronized with the current filter/request key.
    // oxlint-disable-next-line react/set-state-in-effect
    setLoading(true);setError('')
    fetch(`/api/v1/admin/usage?${params}`,{signal:controller.signal,cache:'no-store',credentials:'same-origin'})
      .then(async response=>{if(!response.ok)throw new Error(response.status===403?'仅管理员可访问管理看板。':'看板读取失败，请重试。');return response.json() as Promise<Data>})
      .then(value=>{if(active)setData(value)})
      .catch(e=>{if(active){setData(null);setError(e instanceof Error?e.message:'看板读取失败。')}})
      .finally(()=>{window.clearTimeout(timer);if(active)setLoading(false)})
    return()=>{active=false;controller.abort();window.clearTimeout(timer)}
  },[params,revision,models])
  function days(n:number){setStart(dateString(new Date(Date.now()-(n-1)*86400000)));setEnd(dateString(new Date()));setPage(1)}
  const columns=[
    {title:'时间',dataIndex:'started',render:(v:string)=>new Date(v).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})},
    {title:'账号',dataIndex:'account',render:(v:string|null)=>v||'未知'},
    {title:'来源',dataIndex:'source',width:96,render:(v:Call['source'])=>v==='desktop'?<Tag color="purple">桌面版</Tag>:v==='web'?<Tag color="cyan">网页版</Tag>:'未知'},
    {title:'模块',dataIndex:'module',render:(v:string)=>modules[v]||v},
    {title:'模型 / 技能',render:(_:unknown,r:Call)=><>{r.model}<small>{r.skills.map(s=>s.name).join(' · ')}</small></>},
    {title:'输入 / 输出',render:(_:unknown,r:Call)=>`${number(r.input_tokens)} / ${number(r.output_tokens)}`},
    {title:'缓存命中',dataIndex:'cached_tokens',render:number},
    {title:'首字 / 总耗时',render:(_:unknown,r:Call)=>`${seconds(r.first_ms)} / ${seconds(r.elapsed_ms)}`},
    {title:'请求状态',dataIndex:'status',render:(v:string)=><Tag color={v==='succeeded'?'green':v==='running'?'blue':'orange'}>{labels[v]||v}</Tag>},
  ]
  return <main className="admin-usage" aria-label="管理看板">
    <aside aria-label="看板导航"><strong>数据看板</strong>{['调用概览','调用明细','账号统计','模型与技能'].map((item,i)=><button key={item} onClick={()=>{setSection(item); if(models) onPage?.('usage')}} aria-current={!models && section===item?'page':undefined}><span aria-hidden="true">{['▥','☷','♙','◇'][i]}</span>{item}</button>)}
      <strong>平台配置</strong>
      <button aria-current={models?'page':undefined} onClick={()=>onPage?.('models')}><span aria-hidden="true">⚙</span>云端模型管理</button>
      <a href="/admin/accounts">账号管理 ↗</a>
    </aside>
    <div className="usage-content">
      <Button type="link" onClick={onBack}>← 返回工作区</Button>
      {models ? <AdminModels /> : <>
      <div className="usage-heading"><h1>管理看板</h1><Button href={`/api/v1/admin/usage?${params}&export=true`} disabled={loading||!!error}>导出统计 ↓</Button></div>
      <div className="usage-filters">
        <input aria-label="开始日期" type="date" value={start} onChange={e=>{setStart(e.target.value);setPage(1)}}/><span>—</span><input aria-label="结束日期" type="date" value={end} onChange={e=>{setEnd(e.target.value);setPage(1)}}/>
        {[['今日',1],['近7天',7],['近30天',30]].map(([label,n])=><Button key={label} onClick={()=>days(Number(n))}>{label}</Button>)}
        <Select aria-label="模块筛选" value={module} onChange={v=>{setModule(v);setPage(1)}} options={[{value:'',label:'全部模块'},...Object.entries(modules).map(([value,label])=>({value,label}))]}/>
        <Select aria-label="账号筛选" value={account} onChange={v=>{setAccount(v);setPage(1)}} options={[{value:'',label:'全部账号'},...(data?.options.accounts??[]).map(v=>({value:v,label:v}))]}/>
        <Select aria-label="模型筛选" value={model} onChange={v=>{setModel(v);setPage(1)}} options={[{value:'',label:'全部模型'},...(data?.options.models??[]).map(v=>({value:v,label:v}))]}/>
        <Select aria-label="技能筛选" value={skill} onChange={v=>{setSkill(v);setPage(1)}} options={[{value:'',label:'全部技能'},...(data?.options.skills??[]).map(v=>({value:v.id,label:v.name}))]}/>
        <Button aria-label="刷新看板" onClick={()=>setRevision(v=>v+1)} loading={loading}>↻</Button>
      </div>
      {error&&<Alert type="error" showIcon title={error} action={<Button onClick={()=>setRevision(v=>v+1)}>重试</Button>}/>}
      {data&&<>
        {section==='调用概览'&&<>
          <div className="usage-metrics">{[['模型请求',number(data.summary.requests)],['输入 tokens',compact(data.summary.input_tokens)],['输出 tokens',compact(data.summary.output_tokens)],['缓存输入占比',percent(data.summary.cache_ratio)],['P95 总时延',seconds(data.summary.p95_ms)],['请求成功率',percent(data.summary.success_rate)]].map(([label,value])=><article key={label}><span>{label}</span><strong>{value}</strong></article>)}</div>
          <p className="usage-coverage">用量已知 {data.summary.usage_known} / {data.summary.requests} 次 · 未返回用量的请求显示为未知</p>
          <div className="usage-charts"><section><header><h2>Token 用量趋势</h2><div><Button type={interval==='day'?'primary':'default'} onClick={()=>setInterval('day')}>按日</Button><Button type={interval==='hour'?'primary':'default'} onClick={()=>setInterval('hour')}>按小时</Button></div></header><div className="usage-legend"><span>● 输入</span><span>● 输出</span></div><UsageChart points={data.trend}/></section><section><header><h2>响应时延</h2></header><div className="usage-legend"><span>平均首字 {seconds(data.summary.avg_first_ms)}</span><span>P95 首字 {seconds(data.summary.p95_first_ms)}</span></div><div className="usage-legend"><span>● 平均首字</span><span>● P95 总时延</span></div><UsageChart points={data.trend} latency/></section></div>
        </>}
        {(section==='调用概览'||section==='调用明细')&&<section className="usage-table"><header><h2>{section==='调用概览'?'最近调用':'调用明细'}</h2>{section==='调用概览'&&<Button type="link" onClick={()=>setSection('调用明细')}>查看全部 →</Button>}</header><Table rowKey="id" size="middle" loading={loading} columns={columns} dataSource={data.items} scroll={{x:1050}} pagination={{current:page,pageSize:20,total:data.total,onChange:setPage,showSizeChanger:false}} expandable={{expandedRowRender:r=><dl><dt>调用 ID</dt><dd>{r.id}</dd><dt>轮次 ID</dt><dd>{r.run_id||'未知'}</dd><dt>提供方</dt><dd>{r.provider}</dd><dt>会话 ID</dt><dd>{r.conversation_id||'未知'}</dd></dl>}}/></section>}
        {section==='账号统计'&&<section className="usage-table"><h2>账号统计</h2><Table rowKey="name" dataSource={data.groups.account} columns={[{title:'账号',dataIndex:'name'},{title:'模型请求',dataIndex:'requests'},{title:'输入 tokens',dataIndex:'input_tokens',render:number},{title:'输出 tokens',dataIndex:'output_tokens',render:number},{title:'P95 总时延',dataIndex:'p95_ms',render:seconds},{title:'请求成功率',dataIndex:'success_rate',render:percent}]}/></section>}
        {section==='模型与技能'&&<section className="usage-table"><h2>模型统计</h2><Table rowKey="name" dataSource={data.groups.model} columns={[{title:'模型',dataIndex:'name'},{title:'模型请求',dataIndex:'requests'},{title:'输入 tokens',dataIndex:'input_tokens',render:number},{title:'输出 tokens',dataIndex:'output_tokens',render:number},{title:'缓存输入占比',dataIndex:'cache_ratio',render:percent}]}/><h2>技能</h2><p>使用上方技能筛选查看关联调用；同一请求选择多个技能时按一次调用统计。</p>{data.options.skills.map(s=><Button key={s.id} onClick={()=>{setSkill(s.id);setPage(1);setSection('调用明细')}}>{s.name}</Button>)}</section>}
      </>}
      {!data&&loading&&<p role="status">正在读取调用记录…</p>}
      </>}
    </div>
  </main>
}
