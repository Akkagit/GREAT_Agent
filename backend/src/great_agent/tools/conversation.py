"""Model-visible tools over explicitly published snapshots, never private connections."""
import json


def snapshot_reader(snapshots):
    # Freeze once per turn; no connection credentials or mutable remote state.
    frozen=json.loads(json.dumps(snapshots,ensure_ascii=False))
    async def read_zotero_notes(document_id: str):
        """Read published personal Zotero notes for a selected document. Not paper evidence; no S citations."""
        items=[s for s in frozen if s['document_id']==document_id]
        return {'source_kind':'zotero_personal_notes','notice':'个人笔记和批注不是论文原文；不得冒充S来源或据此编造科学结论。',
                'items':items,'available_documents':[{'document_id':s['document_id'],'title':s['item']['title']} for s in frozen]}
    return read_zotero_notes
