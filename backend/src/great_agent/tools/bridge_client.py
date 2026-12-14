"""GREAT Zotero bridge. Run: python great-zotero-bridge.py --help

Install dependency: python -m pip install httpx
This script listens on no port. It can only read the approved local Zotero API.
"""
import argparse
from contextlib import contextmanager
import getpass
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit

import httpx


def execute(job,config,directory):
    allowed={'test','collections','items','item','attachments','notes','export','download'}
    if job.get('operation') not in allowed:raise ValueError('Unsupported operation')
    if any(str(job.get(k,''))!=str(config.get(k,'')) for k in ('library_type','library_id','collection_key')):
        raise ValueError('Library scope changed; re-pair explicitly')
    from great_agent.tools.zotero import ZoteroAPI
    connection={**config,'backend':'local','api_key':''}
    with ZoteroAPI(connection) as api:
        operation=job['operation'];arguments=job.get('arguments',{})
        fields={'test':set(),'collections':{'start'},'items':{'query','tag','collection','start','qmode'},'item':{'item_key'},
            'attachments':{'item_key','start'},'notes':{'item_key','start'},'export':{'item_key','format'},'download':{'attachment_key','max_bytes'}}
        if not isinstance(arguments,dict) or set(arguments)-fields[operation]:raise ValueError('Unsupported arguments')
        if 'start' in arguments and (type(arguments['start']) is not int or not 0<=arguments['start']<=1000000):raise ValueError('Invalid page')
        if operation=='download':
            max_bytes=arguments.get('max_bytes',0)
            if type(max_bytes) is not int or not 0<max_bytes<=50*1024*1024:raise ValueError('Invalid size')
            target=Path(directory)/'attachment.pdf'
            return api.download(arguments['attachment_key'],target,max_bytes),target
        result=getattr(api,operation)(**arguments)
        if isinstance(result,dict) and getattr(api,'server_id',''):
            result={**result,'server_id':api.server_id}
        return result,None


def server_url(value,allow_local=False):
    parsed=urlsplit(value)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('','/'):
        raise ValueError('Use the website origin only')
    if parsed.scheme!='https' and not (allow_local and parsed.scheme=='http' and parsed.hostname in ('127.0.0.1','localhost')):
        raise ValueError('HTTPS is required for remote servers')
    return value.rstrip('/')


def main():
    parser=argparse.ArgumentParser(description='Outbound-only Zotero bridge. Extract the complete ZIP and install httpx.')
    parser.add_argument('--config',required=True,help='Private device configuration file')
    sub=parser.add_subparsers(dest='command',required=True)
    pair=sub.add_parser('pair');pair.add_argument('--server',required=True)
    pair.add_argument('--library-type',choices=['users','groups'],default='users');pair.add_argument('--library-id',default='0')
    pair.add_argument('--collection-key',default='');pair.add_argument('--root',action='append',required=True,help='Approved local attachment folder, repeatable')
    pair.add_argument('--allow-loopback-http',action='store_true')
    sub.add_parser('run')
    args=parser.parse_args();path=Path(args.config).expanduser().resolve()
    if args.command=='pair':
        if path.exists():raise ValueError('Configuration exists; choose a new file or explicitly remove it first')
        roots=[]
        for raw in args.root:
            root=Path(raw).expanduser().resolve()
            if not root.is_dir() or root==Path(root.anchor):raise ValueError('Choose a specific existing attachment directory')
            roots.append(str(root))
        origin=server_url(args.server,args.allow_loopback_http)
        payload={'code':getpass.getpass('One-time pairing code: '),'library_type':args.library_type,'library_id':args.library_id,'collection_key':args.collection_key}
        with httpx.Client(timeout=15,follow_redirects=False,trust_env=False) as client:
            response=client.post(origin+'/api/v1/tool-bridge/device/pair',json=payload);response.raise_for_status();data=response.json()
        value={**data,'server':origin,'roots':roots}
        path.parent.mkdir(parents=True,exist_ok=True)
        descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(descriptor,'w',encoding='utf-8') as stream:json.dump(value,stream,ensure_ascii=False)
        print('Paired. Keep this configuration private. Run the same config with the run command.')
        return
    config=json.loads(path.read_text(encoding='utf-8'));origin=server_url(config['server'],config['server'].startswith('http://127.0.0.1') or config['server'].startswith('http://localhost'))
    with httpx.Client(timeout=100,follow_redirects=False,trust_env=False,headers={'Authorization':'Bearer '+config['token']}) as client:
        while True:
            try:
                response=client.post(origin+'/api/v1/tool-bridge/device/claim')
                if response.status_code in (401,403):raise SystemExit('Device revoked or unavailable; re-enable or pair again')
                response.raise_for_status();job=response.json()['job']
                if not job:time.sleep(2);continue
                base=origin+'/api/v1/tool-bridge/device/jobs/'+job['id']
                with tempfile.TemporaryDirectory(prefix='great-zotero-') as directory:
                    try:
                        result,file=execute(job,config,directory)
                        if file:
                            with file.open('rb') as stream:client.post(base+'/file',content=stream).raise_for_status()
                        client.post(base+'/result',json={'result':result}).raise_for_status()
                    except Exception:
                        # Local file paths, note contents and credentials never enter diagnostics.
                        client.post(base+'/result',json={'failed':True}).raise_for_status()
            except (httpx.HTTPError,ValueError,KeyError):
                print('Connection interrupted; retrying. No local details were sent.')
                time.sleep(5)


if __name__=='__main__':main()
