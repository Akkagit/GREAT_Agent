import { SkillSelector } from './SkillSelector'
import { useSkillSelection } from './useSkillSelection'
import { useEffect, useRef, useState } from 'react'
import { api, ApiError, browserConfig, type ModelProposalErrorCategory } from '../api/client'
import type { ConversationDetail, ConversationMessage, ConversationSummary, ExperimentCreatedReceipt } from '../api/types'
import { useConversationControls } from './useConversationControls'
import { ConversationActions } from './ConversationActions'
import { RenameTitleButton } from './RenameTitleButton'
import { useTitleEdits } from './useTitleEdits'
import { reconcileMessages } from './conversationMessages'
import { ChatPanel, type ChatMessage, type ChatProgress } from './ChatPanel'
import { ExperimentCreatedCard } from './ExperimentCreatedCard'
import { ModelStream } from './ModelStream'

const conversationFailureMessages: Partial<Record<ModelProposalErrorCategory, string>> = {
  context_budget: '本轮输入超过模型的上下文预算，请缩小材料或技能范围，或新建对话后重试。',
  answer_validation: '模型回答未通过格式或引用校验，请重试。',
  output_truncated: '回答过长被截断，请缩小范围或分段提问。',
}

function rows(items:ConversationMessage[]):ChatMessage[]{return items.map(item=>({id:item.id,requestId:item.request_id,role:item.role,text:item.blocks.filter(block=>block.type==='text').map(block=>block.text).join('\n\n'),cardId:item.blocks.some(block=>block.type==='experiment_created')?`created-${item.id}`:undefined}))}
function receipts(items:ConversationMessage[]):Record<string,ExperimentCreatedReceipt>{
  return Object.fromEntries(items.flatMap(item=>item.blocks.filter(block=>block.type==='experiment_created').map(block=>[`created-${item.id}`,block])))
}

export function GlobalConversation({onOpenExperiment,onExperimentCreated,deferStart=false}:{
  onOpenExperiment?:(id:string)=>void; onExperimentCreated?:()=>void; deferStart?:boolean
}){
  const controls=useConversationControls(),restoreSettings=controls.restore
  const { titles, rememberTitle } = useTitleEdits()
  const [title,setTitle]=useState('新对话'),[items,setItems]=useState<ConversationSummary[]>([])
  const [draftKey,setDraftKey]=useState('loading')
  const skills = useSkillSelection('conversation', draftKey === 'loading' ? undefined : draftKey)
  const [messages,setMessages]=useState<ChatMessage[]>([]),[busy,setBusy]=useState(true),[progress,setProgress]=useState<ChatProgress|null>(null)
  const [created,setCreated]=useState<Record<string,ExperimentCreatedReceipt>>({})
  const [stream,setStream]=useState<{conversationId:string;requestId:string}|null>(null)
  const conversation=useRef<string|null>(null),request=useRef<AbortController|null>(null),owner=useRef<object|null>(null),started=useRef(0)
  useEffect(()=>{
    // 从连接助手直达时只展示工作台外观，关闭抽屉后再创建或恢复对话。
    if (deferStart) return
    const token={};owner.current=token
    api.ensureConversation(null).then(detail => {
      if (owner.current !== token) return
      conversation.current = detail.id
      setDraftKey(detail.id); setTitle(detail.title); restoreSettings(detail.settings)
      setItems(current => [detail, ...current.filter(item => item.id !== detail.id)])
      setMessages(rows(detail.messages)); setCreated(receipts(detail.messages))
    }).catch(()=>{if(owner.current===token)setProgress({status:'failed',elapsedMs:0,errorMessage:'对话记录读取失败，请检查本地服务。'})}).finally(()=>{if(owner.current===token)setBusy(false)})
    api.listConversations(null).then(result=>{if(owner.current===token)setItems(current=>[...current,...(Array.isArray(result)?result:[]).filter(item=>!current.some(saved=>saved.id===item.id))])}).catch(()=>{})
    return()=>{owner.current=null;request.current?.abort()}
  },[restoreSettings,deferStart])
  async function open(id?:string){
    if(busy || request.current)return
    const token=owner.current
    setBusy(true)
    try{
      const detail:ConversationDetail=id?await api.getConversation(id):await api.ensureConversation(null,true)
      if(owner.current!==token)return
      conversation.current=detail.id;setDraftKey(detail.id);setTitle(detail.title);restoreSettings(detail.settings)
      setMessages(rows(detail.messages));setCreated(receipts(detail.messages));setStream(null);setProgress(null)
      setItems(current=>[detail,...current.filter(item=>item.id!==detail.id)])
    }catch{if(owner.current===token)setProgress({status:'failed',elapsedMs:0,errorMessage:'无法打开对话，请重试。'})}
    finally{if(owner.current===token)setBusy(false)}
  }
  useEffect(()=>{if(progress?.status!=='generating')return;const timer=window.setInterval(()=>setProgress(current=>current?.status==='generating'?{...current,elapsedMs:performance.now()-started.current}:current),250);return()=>window.clearInterval(timer)},[progress?.status])
  async function send(message:string){
    if(busy||request.current)return
    const token=owner.current,controller=new AbortController(),requestId=crypto.randomUUID()
    setStream(null)
    request.current=controller;started.current=performance.now();setBusy(true);setProgress({status:'generating',elapsedMs:0});setMessages(current=>[...current,{id:requestId,requestId,role:'user',text:message}])
    try{
      const detail=conversation.current?null:await api.ensureConversation(null)
      if(owner.current!==token||request.current!==controller)return
      if(detail) await skills.bindCreated(detail.id)
      if(owner.current!==token||request.current!==controller)return
      if(detail){conversation.current=detail.id;setDraftKey(detail.id);setTitle(detail.title);setItems(current=>[detail,...current.filter(item=>item.id!==detail.id)]);setMessages(current=>reconcileMessages(current,rows(detail.messages),true));setCreated(current=>({...current,...receipts(detail.messages)}))}
      setStream({conversationId:conversation.current!,requestId})
      const turn=await api.sendConversationMessage(conversation.current!,message,requestId,controller.signal,undefined,{ ...controls.settings, skill_ids: skills.ids })
      if(owner.current!==token||request.current!==controller)return
      const newReceipts=receipts([turn.assistant_message])
      if (turn.conversation_title) {
        setTitle(turn.conversation_title)
        setItems(current => {
          const item = current.find(row => row.id === turn.conversation_id)
          const next = { ...item, id: turn.conversation_id, experiment_id: null, title: turn.conversation_title! }
          return [next, ...current.filter(row => row.id !== next.id)]
        })
      }
      setCreated(current=>({...current,...newReceipts}))
      setMessages(current=>reconcileMessages(current.filter(row=>row.id!==requestId),rows([turn.user_message,turn.assistant_message])));setProgress({status:'completed',elapsedMs:performance.now()-started.current,timings:turn.timings,requestId:turn.request_id})
      if(Object.keys(newReceipts).length)onExperimentCreated?.()
    }catch(error){
      if(owner.current!==token||request.current!==controller)return
      // The server may have committed a draft before its HTTP reply was lost.
      // Recover the durable receipt before inviting another creation request.
      let recovered=false
      try{
        const detail=conversation.current?await api.getConversation(conversation.current):null
        if(owner.current!==token||request.current!==controller)return
        if(detail){
          setTitle(detail.title)
          setItems(current => [detail, ...current.filter(item => item.id !== detail.id)])
          const saved=detail.messages.find(row=>row.role==='assistant'&&row.request_id===requestId&&row.status==='completed')
          setMessages(current=>reconcileMessages(current,rows(detail.messages),true))
          setCreated(current=>({...current,...receipts(detail.messages)}))
          if(saved){
            recovered=true
            setProgress({status:'completed',elapsedMs:performance.now()-started.current,requestId})
            if(Object.keys(receipts([saved])).length)onExperimentCreated?.()
          }
        }
      }catch{ /* Keep the uncertain status visible if recovery is unavailable. */ }
      if(!recovered&&owner.current===token&&request.current===controller)setProgress({status:'failed',elapsedMs:performance.now()-started.current,errorMessage:(error instanceof ApiError && error.category ? conversationFailureMessages[error.category] : undefined) ?? '回复未完成。请先刷新对话记录和实验列表确认结果，再决定是否重新发送。',requestId:error instanceof ApiError?error.requestId:undefined})
      if (!recovered) return false as const
    }
    finally{if(owner.current===token&&request.current===controller){request.current=null;setBusy(false)}}
  }
  function cancel(){request.current?.abort();request.current=null;setBusy(false);setProgress({status:'cancelled',elapsedMs:performance.now()-started.current})}
  const displayTitle = titles.get(draftKey) ?? items.find(item => item.id === draftKey)?.custom_title ?? title
  const renameAction = draftKey !== 'loading' && <RenameTitleButton key={draftKey} label="对话" title={displayTitle}
    onSave={async value => rememberTitle(await api.renameConversation(draftKey, value))} />
  return <ChatPanel title={displayTitle} draftKey={draftKey} controls={controls} skillBlocked={skills.busy || !!skills.error} skillControls={<SkillSelector selection={skills} disabled={busy} />} actions={<ConversationActions items={items} titles={titles} renameAction={renameAction} busy={busy} onNew={()=>void open()} onSelect={id=>void open(id)}/>} messages={messages} busy={busy} onSend={send} onCancel={cancel} progress={progress} renderCard={id=>created[id]&&<ExperimentCreatedCard receipt={created[id]} onOpen={onOpenExperiment}/>} stream={stream&&<ModelStream url={`${browserConfig.apiBaseUrl}/conversations/${encodeURIComponent(stream.conversationId)}/events`} requestId={stream.requestId} active={progress?.status==='generating'}/>}/>
}
