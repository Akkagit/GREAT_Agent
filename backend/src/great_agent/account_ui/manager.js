// Shared table and dialogs. The host supplies a narrow, authenticated transport.
export function mountAccounts(root, call) {
const $ = selector=>root.querySelector(selector)
const $$ = selector=>[...root.querySelectorAll(selector)]
const esc = value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const ico=(name,n=17)=>`<svg class="ic" aria-hidden="true" width="${n}" height="${n}"><use href="#i-${name}"></use></svg>`
$$('[data-icon]').forEach(el=>{el.outerHTML=ico(el.dataset.icon,({Info:14,ChevronDown:16,UserRoundPlus:18})[el.dataset.icon])})
const on='已启用', pending='待激活', off='已停用'

let records=[],page=1,reverse=false,saving=false,disposed=false,readId=0
const pageSize=10
const overlay=$('#overlay')
let noticeTimer,dialogState
const handover='待交接'
const labels={libraries:'知识库移交',devices:'设备与服务授权',jobs:'进行中的任务',configs:'个人配置归档'}
const needsWork=r=>!r.admin&&r.tasks.length>0
const tracking=r=>needsWork(r)&&(r.state===off||r.reminded)
const dateText=t=>Number.isFinite(t)&&t>0&&t<253402000000?new Date(t*1000+28800000).toISOString().slice(0,16).replace('T',' '):'—'
function normalize(u){
 if(!Number.isSafeInteger(u.id)||u.id<=0||!['admin','member'].includes(u.role)||typeof u.enabled!=='boolean'||
    !/^[\w.-]{1,64}$/.test(u.username)||!u.tasks||!/^[a-f0-9]{64}$/.test(u.revision))throw Error('账户服务需升级，请刷新或联系维护人员。')
 const tasks=Object.keys(u.tasks)
 if(tasks.some(t=>!Object.hasOwn(labels,t)||!Number.isSafeInteger(u.tasks[t])||u.tasks[t]<1))throw Error('无法确认交接状态。')
 return {id:u.id,admin:u.role==='admin',tone:u.role==='admin'?0:1+(u.id+3)%5,name:u.username,
     version:u.version,time:dateText(u.created_at),created:u.created_at,expires:dateText(u.expires_at),
     phone:/^\d{4}$/.test(u.phone_tail)?u.phone_tail:u.phone_verified?'legacy':null,
     state:u.pending?pending:u.enabled?on:off,revision:u.revision,reminded:u.notified===true,
     tasks,counts:u.tasks,count:tasks.reduce((n,t)=>n+u.tasks[t],0)}
}
async function refresh(){
 const id=++readId
 $('#problem').hidden=true
 $('.refresh').disabled=true
 try{
  const users=await call('users')
  if(disposed||id!==readId)return false
  records=users.map(normalize)
  if($('#state').value===handover&&!records.some(tracking))$('#state').value=''
  draw()
  return true
 }catch(e){
  if(!disposed&&id===readId){
   records=[];draw()
   $('#problem').textContent=e.message+' 请刷新账户列表。'
   $('#problem').hidden=false
  }
  return false
 }finally{if(!disposed&&id===readId)$('.refresh').disabled=false}
}
const listStatus=r=>!tracking(r)?status(r):`<div class="trackState">${status(r)}<button data-do="blocked" data-id="${r.id}" class="minor">${r.count} 项待交接</button></div>`
function clearFilters(){
 $('#q').value='';$('#state').value='';page=1;draw()
}
const person=(r,here=false)=>`<div class="person"><i class="avatar t${r.tone}">${esc(r.name[0].toUpperCase())}</i><strong title="${esc(r.name)}">${esc(r.name)}</strong>${here&&r.admin?'<small>当前账户</small>':''}</div>`
const role=r=>r.admin?`<span class="role admin">${ico('ShieldCheck',16)}管理员</span>`:'<span class="role">成员</span>'
const status=r=>`<span class="status ${r.state===off?'off':r.state===pending?'pending':''}"><i></i>${r.state}</span>`
const identity=r=>`<div class="personBox">${person(r)}<div class="right">${role(r)}${status(r)}</div></div>`
function mobile(r){
 if(!r.phone)return '<span class="phone none">未绑定</span>'
 const wait=r.state===pending
 const title=wait?'预留号码，待成员本人验证':r.phone==='legacy'?'已验证，历史记录未保存手机尾号':'手机号已验证'
 const number=r.phone==='legacy'?'<span>已验证 <span class="subtle">暂无尾号</span></span>':`<span><span class="prefix">尾号</span><span class="digits">${r.phone}</span></span>`
 return `<span class="phone ${wait?'wait':r.phone==='legacy'?'legacy':''}" title="${title}" aria-label="${title}${r.phone==='legacy'?'':'，尾号'+r.phone}">${ico(wait?'Clock3':'CircleCheck',16)}${number}</span>`
}
function actions(r){
 const b=(cmd,title,css='',icon='')=>`<button data-id="${r.id}" data-do="${cmd}" class="${css}" aria-label="${title} ${esc(r.name)}">${icon?ico(icon,16):''}${title}</button>`
 let links
 if(r.admin) links=[b('personal','账户信息')]
 else if(r.state===pending) links=[b('correct','更正手机号'),b('cancelPending','取消创建','mute')]
 else{
  links=[b('edit','编辑'),b('reset','重置密码'),r.state===on?b('toggle','停用','mute'):b('toggle','启用','green')]
  if(tracking(r))links=[b('edit','编辑'),r.state===on?b('toggle','停用','mute'):b('toggle','启用','green'),b('blocked','查看交接','hold')]
  else if(r.state===off)links.push(b('delete','删除','red'))
 }
 return '<div class="ops">'+links.join('<i></i>')+'</div>'
}

function draw(){
 const q=$('#q').value.trim().toLowerCase(),state=$('#state').value
 $('#counts').innerHTML=[on,pending,off].map(s=>`<button data-do="filter" data-state="${s}" aria-pressed="${s===state}">${s} <b class="${s===pending?'waiting':''}">${records.filter(r=>r.state===s).length}</b></button>`).join('')
 const totalHeld=records.filter(tracking).length
 if(totalHeld)$('#counts').innerHTML+=`<button class="pendingFilter" data-do="filter" data-state="待交接" aria-pressed="${state===handover}" title="查看所有交接尚未完成的账户">${ico('Clock3',14)}待交接 <b>${totalHeld}</b></button>`
 const list=records.filter(r=>(!state||(state===handover?tracking(r):state===r.state))&&(!q||r.name.toLowerCase().includes(q)||r.phone===q&&/^\d{4}$/.test(q)))
 list.sort((a,b)=>Number(!!b.admin)-Number(!!a.admin)||(reverse?1:-1)*(a.created-b.created||a.id-b.id))
 $('#arrow').innerHTML=ico(reverse?'ArrowUp':'ArrowDown',15)
 $('#datehead').setAttribute('aria-sort',reverse?'ascending':'descending')
 const pages=Math.max(1,Math.ceil(list.length/pageSize))
 page=Math.max(1,Math.min(page,pages))
 $('#rows').innerHTML=list.slice((page-1)*pageSize,page*pageSize).map(r=>`<tr>
  <td>${person(r,true)}</td><td>${mobile(r)}</td>
  <td class="date" title="管理员创建的账户显示创建时间，统一为北京时间"><em>注册时间</em>${r.time.slice(0,10)}<span>${r.time.slice(11)}</span></td>
  <td>${role(r)}</td><td>${listStatus(r)}</td><td>${actions(r)}</td>
 </tr>`).join('')
 $('#empty').hidden=!!list.length
 $('#total').textContent=`共 ${list.length} 个账户`
 const pageBtn=(n,label,txt)=>`<button data-do="page" aria-label="${label}" data-page="${n}" ${n<1||n>pages?'disabled':''} ${n===page?'class="chosen" aria-current="page"':''}>${txt}</button>`
 $('#pages').innerHTML=pageBtn(page-1,'上一页',ico('ChevronLeft',15))+Array.from({length:pages},(_,i)=>pageBtn(i+1,'第'+(i+1)+'页',i+1)).join('')+pageBtn(page+1,'下一页',ico('ChevronRight',15))
}
function toast(text){
 const node=$('#toast');node.textContent=text;node.hidden=false;clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>node.hidden=true,4000)
}
const btn=(cmd,label,icon='',css='link',attr='')=>`<button type="button" data-do="${cmd}" class="${css}" ${attr}>${icon?ico(icon,15):''}${label}</button>`
const help=txt=>`<p class="hint">${txt}</p>`
const tips=(txt,css='',icon='Info')=>`<div class="tips ${css}">${ico(icon,16)}<span>${txt}</span></div>`
const impact=lines=>'<ul class="impact">'+lines.map(([icon,line,css=''])=>`<li class="${css}">${ico(icon,16)}<span>${line}</span></li>`).join('')+'</ul>'
function field(name,label,placeholder,options={}){
 const {pwd=false,phone=false,helpText='',action='',inputValue='',divide=false,star=false,lock=false}=options
 const size=phone?11:pwd?128:64
 const key='f-'+name
 return `<div class="field ${divide?'confirm':''}">
 <div class="bar">${lock?ico('LockKeyhole',15):''}<label for="${key}">${label}${star?'<span class="asterisk">*</span>':''}</label>${action}</div>
 <div class="ctrl">${phone?'<span class="code">+86</span>':''}
 <input id="${key}" type="${pwd?'password':phone?'tel':'text'}" name="${name}" value="${esc(inputValue)}" placeholder="${esc(placeholder)}" maxlength="${size}" ${phone?'inputmode="numeric"':''} required spellcheck="false" autocomplete="off" data-1p-ignore data-lpignore="true">
 ${pwd?btn('see','','Eye','iconbtn',`aria-label="显示${label}" aria-pressed="false"`):''}</div>${helpText?help(helpText):''}</div>`
}
const current=(divide=true)=>field('current','管理员当前密码','请输入管理员当前密码',{pwd:true,lock:true,divide})
const username=r=>field('username','用户名','请输入用户名',{inputValue:r?.name||'',action:r?'':btn('generateUser','生成用户名','Shuffle'),helpText:'1–64 位，支持字母、数字、下划线、点和短横线。'})
const newPass=(gen=false)=>field('password','新密码','请输入新密码',{pwd:true,helpText:'密码长度为 12–128 位。',action:gen?btn('generate','生成随机密码','Shuffle'):''})+field('repeat','确认新密码','请再次输入新密码',{pwd:true})

function phoneField(placeholder,helpText=''){
 return field('phone','中国大陆手机号',placeholder,{phone:true,star:true,helpText})
}
function taskList(r,manager){
 const actions={libraries:['BookOpen','transfer','移交','请确认全部私人知识库的授权及接收人。'],
  devices:['MonitorSmartphone','revoke','撤销','解除设备授权及个人服务连接，保留本机资料。'],
  jobs:['Clock3',null,'','等待任务完成，或在对应模块终止后重新检查。'],
  configs:['Archive','archive','归档','停用后确认归档，文件由原账户 ID 隔离保留。']}
 if(!needsWork(r))return ''
 return '<div class="tasks">'+r.tasks.map(k=>{
   const [icon,key,label,desc]=actions[k]
   const show=manager&&key&&(k!=='configs'||r.state===off)
   return `<div class="taskLine"><span class="taskIcon">${ico(icon,19)}</span>
    <div class="taskInfo"><strong>${labels[k]}（${r.counts[k]}）</strong><p>${desc}</p></div>
    ${show?btn(key,label,'','btn compact'):''}</div>`
 }).join('')+'</div>'
}
function handButtons(mode,r){
 if(mode==='blocked'&&needsWork(r))return btn('message','复制提醒','ClipboardCopy','link copyAlert')+btn('close','稍后处理','','btn')+btn('check','重新检查','RefreshCw','btn primary')
 if(mode==='message')return btn('backTasks','返回清单','','btn')+btn('copyText','复制内容','ClipboardCopy','btn primary')
 if(mode==='choose'&&r.state===on&&needsWork(r)&&!r.reminded)return btn('close','取消','','btn')+btn('stayEnabled','先提醒成员','Bell','btn primary')+btn('holdNow','直接停用','','btn')
 return ''
}
function content(mode,r){
 const data=(title,icon,submit,body,tone='',cancel='取消')=>({title,icon,submit,body,tone,cancel})
 switch(mode){
 case 'create':return data('新建用户','UserRoundPlus','创建待激活账户',
  username()+phoneField('请输入 11 位手机号','每个手机号只能绑定一个账户。请先与成员核对号码。')+
  '<div class="grid">'+field('password','初始密码','12–128 位',{pwd:true,action:btn('generate','生成随机密码','Shuffle')})+field('repeat','确认密码','请再次输入初始密码',{pwd:true})+
  '<div class="span2">'+help('初始密码仅用于激活，请通过安全渠道交给成员。')+'</div></div>'+
  current()+tips('成员需在 48 小时内用初始密码登录，验证手机并设置个人密码。逾期自动释放预留信息。','','Smartphone'))
 case 'delete':
  if(needsWork(r))return content('blocked',r)
  return data('删除账户','Trash2','永久删除',
   identity(r)+tips('删除后无法恢复，原用户名将保留，不能重新注册。','danger','CircleAlert')+
   impact([['UserRoundX','删除该账户，使其在桌面端和网页版退出登录。'],
   ['Smartphone',r.phone?'解除手机绑定，原手机号可重新注册。':'此账户未绑定手机号，无需解绑。'],
   ['Archive','保留团队共享资料、历史记录和本机文件。']])+
   field('match','输入用户名以确认删除',r.name,{divide:true,helpText:r.name.length>16?'请完整输入 '+esc(r.name):''})+current(false),'danger')
 case 'blocked':{
  const ready=!needsWork(r)
  const alert=ready?'已完成全部交接。'+(r.state===off?'返回列表后可手动删除此账户。':'账户仍在使用中。如需删除，请先停用。'):
    r.state===off?'此账户已停用，仍有 '+r.count+' 项待交接。完成后才能删除。':
    '已提醒成员。完成交接前保持原登录权限，必要时可先停用。'
  return data(ready?'交接已完成':'账户交接清单',ready?'CircleCheck':'ListFilter','',
   identity(r)+tips(alert,ready?'good':r.state===off?'warn':'',ready?'CircleCheck':'CircleAlert')+
   taskList(r,true)+
   (ready?tips('系统不会自动删除账户。','neutral'):
   r.state===off?tips('成员已无法登录。如需本人配合，可复制提醒并通过已有联系渠道转达。','neutral','Bell'):
     tips('成员可在工作台查看提醒。完成后请重新检查。','neutral','Bell')),ready?'':'warn','返回列表')
 }
 case 'message':return data('交接提醒','ClipboardCopy','',
   tips('请将下方内容转交给成员。提醒中不包含资料名称、手机号或登录凭据。','neutral')+
   `<div class="message" tabindex="0">${r.state===off?'你的 GREAT 账户已停用，资料仍保留。':'你的 GREAT 账户有待交接事项。'}请联系管理员确认${r.tasks.map(t=>labels[t]).join('和')}。无需提供密码或短信验证码。</div><div class="copyState" aria-live="polite"></div>`,'','返回清单')
 case 'archive':return data('归档个人配置','Archive','确认归档',identity(r)+tips('将确认保留该账号的配置文件。删除账号后，其他成员仍不能访问这些配置。')+current())
 case 'transfer':return data('移交知识库','BookOpen','确认移交',
   identity(r)+tips('将移交该账户名下全部 '+r.counts.libraries+' 个私人知识库。未获授权请取消，资料将继续保留。','warn')+
   `<div class="field"><label class="bar" for="recipient">接收成员</label><select name="recipient" id="recipient" required><option value="">请选择已确认接收的成员</option>${records.filter(a=>a.state===on&&a.id!==r.id).map(a=>`<option value="${a.id}">${esc(a.name)}</option>`).join('')}</select></div><label class="checkRow"><input type="checkbox" name="authorized" required>我已获得资料所有人的授权和接收人的同意</label>`+current())
 case 'revoke':return data('撤销设备授权','UserRoundX','撤销授权',
   identity(r)+tips('撤销全部设备及服务授权，取消相关连接任务，清除服务端连接凭据。已导入的资料保留。','warn')+current(),'warn')
 case 'personal':return data('账户信息','UserRoundCog','',identity(r)+
   `<div class="asset">手机号码${mobile(r)}</div><div class="asset">注册时间<b>${r.time}</b></div>`,'','关闭')
 case 'choose':return data('停用前检查','CircleAlert','',
   identity(r)+tips('该成员有 '+r.count+' 项未完成的交接。若需本人处理，建议先提醒成员。','warn')+
   taskList(r,false)+tips('直接停用会立刻撤销登录权限，后续由管理员处理交接。','neutral'),'warn')
 case 'notify':return data('提醒成员交接','Bell','发送站内提醒',
   identity(r)+tips('成员将在工作台看到待办。账户保持启用，不发送短信。')+taskList(r,false)+current())
 case 'phones':return data('手机号显示规则','Smartphone','',
  '<div class="phoneRules">'+[
    [{phone:'8176',state:on},'号码已经验证。列表只显示最后四位，可输入四位尾号查找。'],
    [{phone:'legacy',state:on},'历史记录未保存尾号。下次用短信验证码登录后可补全。'],
    [{phone:'6208',state:pending},'这是管理员预留的手机号。成员本人完成验证后才能使用账户。'],
    [{phone:null,state:on},'历史账户未绑定手机，可继续使用账号密码登录。']
  ].map(([u,t])=>'<section>'+mobile(u)+'<p>'+t+'</p></section>').join('')+'</div>','','关闭')
 case 'correct':return data('更正预留手机号','Smartphone','保存修改',
   identity(r)+phoneField('原号码尾号 '+r.phone,'预留至 '+r.expires+'，更正后旧验证码失效。')+current())
 case 'cancelPending':return data('取消创建账户','UserRoundX','确认取消创建',
   identity(r)+tips('将释放预留的用户名和手机号，初始密码及验证码随即失效。','warn')+current(),'warn','返回')
 case 'edit':return data('编辑成员','PenLine','保存修改',username(r)+
  `<div class="asset">手机号${mobile(r)}</div>`+current()+tips('修改用户名后，该成员需重新登录。此操作不修改手机号。','neutral'))
 case 'reset':return data('重置成员密码','KeyRound','确认重置',identity(r)+newPass(true)+current()+tips('重置后，该成员需在桌面端和网页版重新登录。','neutral'))
 case 'toggle':return data(r.state===on?'停用账户':'启用账户',r.state===on?'UserRoundX':'UserRoundCheck',r.state===on?'确认停用':'确认启用',
    identity(r)+current(false)+tips(r.state===on?'将撤销该成员的登录会话，暂停密码登录和短信登录。已保存的数据和手机号绑定都会保留。':'成员可再次登录，原密码和手机号绑定保持不变。','neutral'))
 }
}
function formHTML(mode,r){
 const d=content(mode,r)
 const submit=d.submit?`<button class="btn ${d.tone==='danger'?'danger':'primary'}" type="submit" ${mode==='delete'?'disabled':''}>${d.submit}</button>`:''
 const cls=d.submit?'btn':'btn primary'
 return `<form autocomplete="off" novalidate>
 <div class="head"><span class="mark ${d.tone}">${ico(d.icon,21)}</span><h2 id="dialog-title">${d.title}</h2>
 <button type="button" class="iconbtn" aria-label="关闭" data-do="close">${ico('X',19)}</button></div>
 <div class="body">${d.body}<p class="feedback" role="alert" hidden></p></div>
 <div class="foot">${handButtons(mode,r)||btn('close',d.cancel,'',cls)+submit}</div></form>`
}
function closeDialog(){
 overlay.close();overlay.replaceChildren();dialogState=null
}
function openDialog(mode,r){
 if(overlay.open)closeDialog()
 if(mode==='delete'&&needsWork(r))mode='blocked'
 if(mode==='toggle'&&r.state===on&&needsWork(r)&&!r.reminded)mode='choose'
 if(mode==='holdNow')mode='toggle'
 dialogState={mode,r}
 $('#toast').hidden=true
 overlay.innerHTML=formHTML(mode,r)
 overlay.showModal()
 const first=overlay.querySelector('input,select')
 if(first)first.focus({preventScroll:true})
}
function warn(text){
 const node=overlay.querySelector('.feedback')
 node.textContent=text;node.hidden=!text
 if(text)node.scrollIntoView?.({block:'nearest'})
}
function updateState(){
 if(!dialogState)return
 const f=overlay.querySelector('form').elements
 if(dialogState.mode==='delete')overlay.querySelector('[type=submit]').disabled=f.match.value!==dialogState.r.name||!f.current.value
}

async function recheck(r){
 if(!await refresh()){
  if(!disposed&&overlay.open)warn('暂时无法确认交接状态，请稍后重新检查。')
  return
 }
 if(disposed)return
 const latest=records.find(u=>u.id===r.id)
 if(latest)openDialog('blocked',latest)
 else {closeDialog();toast('账户已不存在。')}
}
async function save(e){
 e.preventDefault()
 if(!dialogState||saving)return
 const {mode,r}=dialogState
 const form=e.target,f=form.elements
 if(!form.querySelector('[type=submit]'))return
 const username=f.username?.value.trim(),password=f.password?.value,phone=f.phone?.value.trim()
 if(f.username&&!/^[A-Za-z0-9_.-]{1,64}$/.test(username))return warn('请检查用户名格式。')
 if(mode==='edit'&&username===r.name)return warn('请先修改用户名。')
 if(f.phone&&!/^1[3-9]\d{9}$/.test(phone))return warn('请输入 11 位中国大陆手机号。')
 if(f.password){
  if(Array.from(password).length<12||password.length>128)return warn('密码长度须为 12–128 位。')
  if(password!==f.repeat.value)return warn('两次输入的密码不一致。')
 }
 if(f.match&&f.match.value!==r.name)return warn('请完整输入目标用户名。')
 if(mode==='transfer'&&(!f.recipient.value||!f.authorized.checked))return warn('请选择接收成员并确认授权。')
 if(!f.current.value)return warn('请输入管理员当前密码。')
 const args={id:r?.id,previousName:r?.name,previousEnabled:r?.state===on,revision:r?.revision,version:r?.version,
    currentPassword:f.current.value,username,password,phone,recipient:f.recipient?.value,authorized:f.authorized?.checked}
 saving=true
 for(const el of form.elements)el.disabled=true
 warn('')
 try{
  await call(mode==='cancelPending'?'cancel':mode,args)
  if(disposed)return
  closeDialog()
  if(mode==='create'){clearFilters();reverse=false}
  if(['transfer','revoke','archive'].includes(mode))return await recheck(r)
  if(await refresh())toast(({create:'已创建待激活账户，预留有效期 48 小时。',cancelPending:'已取消创建。',correct:'预留手机号已更正。',notify:'工作台提醒已开启，成员仍可登录。',delete:'已永久删除账户。',reset:'成员密码已重置。',edit:'用户名已修改。',toggle:r?.state===on?'已停用账户。':'已启用账户。'})[mode])
 }catch(err){
  if(disposed)return
  f.current.value=''
  for(const el of form.elements)el.disabled=false
  updateState()
  warn(err.message)
 }finally{saving=false}
}
function click(e){
 const b=e.target.closest('button[data-do]')
 if(!b||b.disabled||saving)return
 const cmd=b.dataset.do,r=records.find(a=>a.id===Number(b.dataset.id)),f=b.form?.elements
 switch(cmd){
 case 'page':page=Number(b.dataset.page);return draw()
 case 'filter':$('#state').value=$('#state').value===b.dataset.state?'':b.dataset.state;page=1;return draw()
 case 'clear':return clearFilters()
 case 'refresh':return refresh()
 case 'order':reverse=!reverse;page=1;return draw()
 case 'close':return closeDialog()
 case 'message':case 'transfer':case 'revoke':case 'archive':case 'holdNow':return openDialog(cmd,dialogState.r)
 case 'stayEnabled':return openDialog('notify',dialogState.r)
 case 'backTasks':return openDialog('blocked',dialogState.r)
 case 'check':return recheck(dialogState.r)
 case 'copyText':{
  const body=overlay.querySelector('.message'),state=overlay.querySelector('.copyState')
  const select=()=>{(root.getSelection?.()||window.getSelection()).selectAllChildren(body);state.textContent='已选中提醒，请按 Ctrl+C 复制。'}
  if(navigator.clipboard?.writeText)navigator.clipboard.writeText(body.textContent).then(()=>{state.textContent='已复制，请通过已有联系渠道转达。'},select)
  else select()
  return
 }
 case 'see':{
  const inp=b.previousElementSibling
  const show=inp.type==='password';inp.type=show?'text':'password'
  b.setAttribute('aria-pressed',String(show));b.setAttribute('aria-label',(show?'隐藏':'显示')+b.getAttribute('aria-label').slice(2))
  b.innerHTML=ico(show?'EyeOff':'Eye',16);return
 }
 case 'generateUser':f.username.value='great_'+random(10);return warn('')
 case 'generate':f.password.value=f.repeat.value=random(20);f.password.focus();return warn('')
 default:return openDialog(cmd,r)
 }
}
function random(n){
 const alphabet='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
 return Array.from(crypto.getRandomValues(new Uint8Array(n)),x=>alphabet[x&63]).join('')
}
root.addEventListener('click',click)
$('#q').addEventListener('input',()=>{page=1;draw()})
$('#state').addEventListener('change',()=>{page=1;draw()})
overlay.addEventListener('cancel',e=>{e.preventDefault();if(!saving)closeDialog()})
overlay.addEventListener('input',()=>{warn('');updateState()})
overlay.addEventListener('submit',save)
refresh()
return ()=>{
 disposed=true
 clearTimeout(noticeTimer)
 root.removeEventListener('click',click)
 if(overlay.open)closeDialog()
}
}
