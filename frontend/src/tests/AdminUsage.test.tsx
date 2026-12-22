import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { AdminUsage } from '../pages/AdminUsage'
import { AccountActions } from '../components/AccountActions'

afterEach(()=>vi.restoreAllMocks())
const summary={requests:1,input_tokens:1200,output_tokens:200,cache_ratio:.5,p95_ms:3200,p95_first_ms:800,avg_first_ms:800,success_rate:1,usage_known:1}
const fixture={summary,trend:[{date:'2026-12-06',...summary}],items:[{id:'c1',started:'2026-12-06T10:00:00Z',account:'alice',module:'knowledge',model:'GLM-4.7',skills:[],input_tokens:1200,output_tokens:200,cached_tokens:null,first_ms:null,elapsed_ms:3200,status:'succeeded'}],total:1,options:{accounts:['alice'],models:['GLM-4.7'],skills:[]},groups:{account:[{name:'alice',...summary}],model:[{name:'GLM-4.7',...summary}]}}

it('renders actual usage, unknown fields, navigation and export',async()=>{
  const fetcher=vi.spyOn(globalThis,'fetch').mockResolvedValue(new Response(JSON.stringify(fixture)))
  const back=vi.fn()
  render(<AdminUsage onBack={back}/> )
  expect((await screen.findAllByText('1.2K')).length).toBeGreaterThan(0)
  expect(screen.getByText('未知 / 3.2 s')).toBeInTheDocument()
  expect(screen.getByRole('img',{name:'Token用量图'})).toBeInTheDocument()
  expect(screen.getByRole('link',{name:'导出统计 ↓'}).getAttribute('href')).toContain('export=true')
  fetcher.mockImplementation(async()=>new Response(JSON.stringify(fixture)))
  fireEvent.click(screen.getByRole('button',{name:'账号统计'}))
  expect(screen.getByRole('columnheader',{name:'账号'})).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'← 返回工作区'}));expect(back).toHaveBeenCalledOnce()
})

it('shows permission rejection and does not show data',async()=>{
  vi.spyOn(globalThis,'fetch').mockResolvedValue(new Response('{}',{status:403}))
  render(<AdminUsage onBack={()=>{}}/> )
  expect(await screen.findByText('仅管理员可访问管理看板。')).toBeInTheDocument()
  expect(screen.queryByRole('img',{name:'Token用量图'})).not.toBeInTheDocument()
})

it('keeps both clients together with an unknown source for older calls',async()=>{
  const items=['web','desktop',null].map((source,i)=>({...fixture.items[0],id:String(i),source}))
  vi.spyOn(globalThis,'fetch').mockResolvedValue(new Response(JSON.stringify({...fixture,items,total:3})))
  render(<AdminUsage onBack={()=>{}}/>)
  const header=await screen.findByRole('columnheader',{name:'来源'}) as HTMLTableCellElement
  const column=screen.getAllByRole('row').filter(row=>row.hasAttribute('data-row-key'))
    .map(row=>row.children[header.cellIndex]?.textContent)
  expect(column).toEqual(['网页版','桌面版','未知'])
})

it('only offers dashboard entry for a verified administrator',async()=>{
  vi.spyOn(globalThis,'fetch').mockResolvedValue(new Response(JSON.stringify({id:1,username:'owner',role:'admin'})))
  const open=vi.fn()
  await act(async()=>{render(<AccountActions onDashboard={open}/> )})
  fireEvent.click(screen.getByRole('button',{name:'管理看板'}));expect(open).toHaveBeenCalledOnce()
})
