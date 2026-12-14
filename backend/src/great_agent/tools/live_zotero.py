"""Owner-scoped live metadata tools. They never import PDFs or write Zotero."""
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
from time import monotonic

from .zotero import ToolError,summary
from .source_gateway import SourceGateway, local_allowed


def directory_requested(question):
    # Only a direct directory read bypasses the model and selected skills.
    if (re.search(r'论文|文章|文献(?!库)|papers?|articles?', question, re.I)
            and re.search(r'哪些|多少|几篇|相关|检索|搜索|查找|所有|全部|search|find|how many|which', question, re.I)):
        return False
    if re.search(r'不要|别|无需|不用|如何|怎么|教程|帮助|步骤|分析|解析|报告|全文|导入|删除|修改|创建|新增|移动|重命名|how\b|analy[sz]|report|import|delete|create|rename',question,re.I):
        return False
    return bool(re.search(r'zotero',question,re.I)
                and re.search(r'目录|分类|文件夹|collections?',question,re.I)
                and re.search(r'查看|返回|列出|显示|查询|获取|有哪些|结构|列表|list\b|show\b|display\b',question,re.I))


def metadata_requested(question):
    return bool(re.search(r'zotero',question,re.I) and re.search(r'目录|分类|检索|搜索|查找|连接|书目|列表|有哪些|多少篇',question)
                and not re.search(r'分析|解析|报告|公式|全文',question))


class LiveZotero:
    def __init__(self,store,owner,*,allow_local=None,factory=None):
        self.store,self.owner,self.factory=store,owner,factory
        self._allow_local_override=allow_local
        self.calls=[]

    @property
    def allow_local(self):
        # Production permissions can change while a long inventory is running.
        return local_allowed(self.store,self.owner) if self._allow_local_override is None else self._allow_local_override

    def catalog(self):
        if not self.store.service_enabled():return {'items':[],'message':'Zotero 服务已停用。'}
        values=[c for c in self.store.list(self.owner) if c['enabled'] and (c['backend']!='local' or self.allow_local)]
        return {'items':[{k:c[k] for k in ('id','name','backend','library_type','library_id','collection_key')} for c in values[:10]],
                'total':len(values),'notice':'仅当前账号的只读连接；此列表不是论文正文。'}

    @contextmanager
    def api(self,identifier):
        factory = (lambda connection, **kwargs: self.factory(connection)) if self.factory else None
        gateway = SourceGateway(self.store, self.owner, allow_local=lambda: self.allow_local, factory=factory)
        with gateway.open(identifier) as (api, _):
            yield api

    def libraries(self):
        result=self.catalog()
        self.calls.append({'tool':'list_zotero_libraries','returned':len(result['items'])})
        return result

    def collections(self,connection_id,start=0):
        if type(start) is not int or not 0<=start<=100000:raise ToolError('分类分页参数无效。')
        with self.api(connection_id) as api:result=api.collections(start)
        self.calls.append({'tool':'list_zotero_collections','connection_id':connection_id,'start':start,
                           'returned':len(result['items']),'total':result['total']})
        return result

    def search(self,connection_id,query,collection='',start=0):
        if not isinstance(query,str) or len(query)>300 or type(start) is not int or not 0<=start<=100000:
            raise ToolError('Zotero 检索参数无效。')
        with self.api(connection_id) as api:result=api.items(query=query,collection=collection,start=start)
        result['items']=[{k:i.get(k) for k in ('key','title','authors','date','doi','children')} for i in result['items']]
        self.calls.append({'tool':'search_zotero_library','connection_id':connection_id,'query':query,'start':start,'returned':len(result['items'])})
        return {**result,'notice':'书目元信息不是论文全文；分析原文需要导入或选择文献。'}

    def topic_capabilities(self, connection_id):
        with self.api(connection_id) as api:
            result = api.test()
        self.calls.append({'tool': 'test_zotero_connection', 'connection_id': connection_id,
                           'topic_metadata_v1': bool(result.get('capabilities', {}).get('topic_metadata_v1'))})
        return result

    def topic_page(self, connection_id, *, query='', start=0, collection='', capabilities=None):
        modern = bool((capabilities or {}).get('topic_metadata_v1'))
        with self.api(connection_id) as api:
            arguments = {'query': query if modern else '', 'start': start, 'collection': collection}
            if modern:
                arguments['qmode'] = 'everything'
            result = api.items(**arguments)
        self.calls.append({'tool': 'search_zotero_library', 'connection_id': connection_id,
            'query': arguments['query'], 'start': start, 'returned': len(result['items']),
            'query_mode': 'everything' if modern else 'legacy_catalog', 'total_known': result.get('total_known', False)})
        if not modern:
            # Older clients can still enumerate and read individual metadata.
            # Their fallback total=start+count was not an authoritative total.
            result = {**result, 'total_known': False,
                      'next_start': start + len(result['items']) if result['items'] else None}
        return {**result, 'query_applied': modern or not query}

    def metadata(self, connection_id, item_key):
        with self.api(connection_id) as api:
            row = api.item(item_key)
        return summary(row)

    def directory_report(self):
        catalog=self.catalog();connections=catalog['items']
        lines=[];started=monotonic()
        if len(connections)>3 or catalog.get('total',0)>3:
            lines.append('本轮最多查询前 3 个连接；其他连接请在“文档与解析 → Zotero”中单独查看。')
        if not connections:
            lines=['当前账号没有可用的 Zotero 连接。请在右上角“技能管理 → 工具服务”添加连接或配对设备。']
        for connection in connections[:3]:
            if monotonic()-started>25:
                lines.append('目录查询时间已用完；其余连接请在“文档与解析 → Zotero”中单独查看。')
                break
            title=re.sub(r'[\r\n\[\]`*<>]',' ',connection['name'])[:100]
            lines.append('### '+title)
            rows=[];total=0
            try:
                for start in range(0,100,25):
                    if monotonic()-started>25:break
                    page=self.collections(connection['id'],start);rows.extend(page['items']);total=page['total']
                    if len(rows)>=total or not page['items'] or monotonic()-started>25:break
                by_parent={}
                keys={r['key'] for r in rows}
                for row in rows:
                    parent=row.get('parent') if row.get('parent') in keys else ''
                    by_parent.setdefault(parent,[]).append(row)
                visited=set()
                def render(parent,level=0):
                    for row in by_parent.get(parent,[]):
                        if row['key'] in visited:continue
                        visited.add(row['key'])
                        name=re.sub(r'[\r\n\[\]`*<>]',' ',str(row['name']))[:200]
                        lines.append('  '*min(level,8)+'- '+name)
                        if level<8:render(row['key'],level+1)
                render('')
                for row in rows:
                    if row['key'] not in visited:
                        lines.append('- '+re.sub(r'[\r\n\[\]`*<>]',' ',str(row['name']))[:200])
                lines.append(f'\n已读取 {len(rows)} / {total} 个分类。'+('目录较多，可在“文档与解析 → Zotero”分页查看其余分类。' if len(rows)<total else ''))
                if not rows:lines.append('此连接范围内暂无分类；仍可在 Zotero 文献来源中浏览未分类条目。')
            except ToolError as error:
                lines.append(error.message)
        lines.append('\n目录来自实际连接；不可用的连接已单独提示。本轮没有下载或导入论文，也没有调用模型。')
        return {'text':'\n\n'.join(lines),'source_ids':[],'answerable':True,
                'metrics':{'response_kind':'tool_result','zotero_tool_calls':self.calls or [{'tool':'list_zotero_libraries','returned':0}],
                           'physical_model_requests':0,'model_requests':0,'tool_calls':len(self.calls)},'outbound_messages':[]}
