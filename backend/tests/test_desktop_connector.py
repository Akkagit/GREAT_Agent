"""Disposable config/profile and mocked network checks for the desktop connector."""
import json
import os
from pathlib import Path
from threading import Event
from uuid import uuid4

import httpx
import pytest

from great_agent.tools import desktop_connector as desktop


def bootstrap(**changes):
    return {'version': 1, 'server': 'https://great.example', 'code': 'one-use-code-0123456789012345',
            'library_type': 'users', 'library_id': '0', 'collection_key': '', 'pairing_id': str(uuid4()),
            'expires_at': 2000000000, **changes}


class FakeVault:
    def protect(self, value): return 'encrypted:' + value[::-1]
    def unprotect(self, value):
        if not value.startswith('encrypted:'): raise ValueError('not encrypted')
        return value[len('encrypted:'):][::-1]


def connection(root, **changes):
    return {'connection_id': str(uuid4()), 'pairing_id': str(uuid4()), 'token': 'device-token-01234567890123456789',
            'server': 'https://great.example', 'roots': [str(root.resolve())], 'library_type': 'users',
            'library_id': '0', 'collection_key': '', 'allow_loopback_http': False, **changes}


def test_detects_only_explicit_profile_and_default_storage_without_scanning(tmp_path):
    home, appdata = tmp_path/'home', tmp_path/'appdata'
    default = home/'Zotero/storage'; default.mkdir(parents=True)
    custom = tmp_path/'custom Zotero/storage'; custom.mkdir(parents=True)
    profile = appdata/'Zotero/Zotero/Profiles/one.default'; profile.mkdir(parents=True)
    (profile.parent.parent/'profiles.ini').write_text('[Profile0]\nIsRelative=1\nPath=Profiles/one.default\n')
    (profile/'prefs.js').write_text('user_pref("extensions.zotero.useDataDir", true);\nuser_pref("extensions.zotero.dataDir", '+json.dumps(str(custom.parent))+');\n', encoding='utf-8')
    ignored = tmp_path/'arbitrary/storage'; ignored.mkdir(parents=True)
    assert desktop.discover_storage(home=home, appdata=appdata) == [custom.resolve(), default.resolve()]
    (profile/'prefs.js').write_text('user_pref("extensions.zotero.useDataDir", false);\nuser_pref("extensions.zotero.dataDir", '+json.dumps(str(custom.parent))+');\n')
    assert desktop.discover_storage(home=home, appdata=appdata) == [default.resolve()]


def test_bootstrap_loaded_from_given_executable_folder_with_strict_bounds(tmp_path):
    folder = tmp_path/'client'; folder.mkdir()
    value = bootstrap(); (folder/desktop.BOOTSTRAP_NAME).write_text(json.dumps(value))
    assert desktop.read_bootstrap(folder, now=1000)['pairing_id'] == value['pairing_id']
    for changes in ({'server':'https://user:secret@evil.example'}, {'server':'https://great.example/path'},
                    {'server':'http://great.example'}, {'library_id':'../../x'}, {'library_type':'bad'},
                    {'collection_key':'ABC'}, {'version':True}, {'extra':'invalid'}):
        with pytest.raises(desktop.ConnectorError): desktop.validate_bootstrap(bootstrap(**changes), now=1000)
    with pytest.raises(desktop.ConnectorError, match='过期'):
        desktop.validate_bootstrap(bootstrap(expires_at=5), now=1000)
    assert desktop.validate_bootstrap(bootstrap(server='http://127.0.0.1:8765', allow_loopback_http=True), now=1000)['allow_loopback_http']
    (folder/desktop.BOOTSTRAP_NAME).write_bytes(b'x'*(desktop.MAX_CONFIG_BYTES+1))
    with pytest.raises(desktop.ConnectorError): desktop.read_bootstrap(folder, now=1000)


def test_pair_requires_explicit_authorization_before_local_or_network_access(tmp_path):
    calls = []
    def forbidden(**kwargs): calls.append(kwargs); raise AssertionError('Network before authorization')
    store = desktop.ConfigStore(tmp_path/'private', vault=FakeVault())
    with pytest.raises(desktop.ConnectorError, match='确认'):
        desktop.pair_device(bootstrap(), [tmp_path], approved=False, store=store, client_factory=forbidden, local_check=forbidden)
    assert calls == [] and not (tmp_path/'private').exists()


def test_pair_saves_only_scope_from_bundle_and_encrypted_token_then_resumes(tmp_path):
    storage = tmp_path/'storage'; storage.mkdir()
    value = bootstrap(); identifier = str(uuid4()); local_calls = []
    def transport(request):
        assert request.url == 'https://great.example/api/v1/tool-bridge/device/pair'
        assert not request.headers.get('Authorization')
        assert json.loads(request.content) == {k:value[k] for k in ('code','library_type','library_id','collection_key')}
        return httpx.Response(200, json={'connection_id':identifier,'token':'device-token-01234567890123456789',
            'library_type':'users','library_id':'0','collection_key':''})
    def client_factory(**kwargs):
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return httpx.Client(transport=httpx.MockTransport(transport), **kwargs)
    store = desktop.ConfigStore(tmp_path/'private', vault=FakeVault())
    result = desktop.pair_device(value, [storage], approved=True, store=store, client_factory=client_factory,
                                 local_check=lambda config:local_calls.append(config))
    assert result['connection_id'] == identifier and result['roots'] == [str(storage.resolve())]
    assert len(local_calls) == 1
    assert store.latest() == result
    assert all(b'device-token-01234567890123456789' not in file.read_bytes() for file in (tmp_path/'private').rglob('*') if file.is_file())
    assert all(b'one-use-code' not in file.read_bytes() for file in (tmp_path/'private').rglob('*') if file.is_file())
    bundle_dir = tmp_path/'download'; bundle_dir.mkdir(); (bundle_dir/desktop.BOOTSTRAP_NAME).write_text(json.dumps(value))
    state = desktop.launch_state(bundle_dir, store, now=1000)
    assert state.connection == result and state.bootstrap is None


def test_pair_rejects_changed_server_scope_and_does_not_persist(tmp_path):
    identifier = str(uuid4())
    factory = lambda **kwargs:httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,json={
        'connection_id':identifier,'token':'device-token-01234567890123456789', 'library_type':'users','library_id':'99','collection_key':''})), **kwargs)
    store = desktop.ConfigStore(tmp_path/'private',vault=FakeVault())
    with pytest.raises(desktop.ConnectorError):
        desktop.pair_device(bootstrap(), [tmp_path], approved=True,store=store,client_factory=factory,local_check=lambda config:None)
    assert store.latest() is None


def test_pair_expiry_is_friendly_and_never_echoes_credentials(tmp_path):
    value = bootstrap()
    factory = lambda **kwargs:httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(401,json={'detail':value['code']})), **kwargs)
    with pytest.raises(desktop.ConnectorError) as caught:
        desktop.pair_device(value,[tmp_path],approved=True,store=desktop.ConfigStore(tmp_path/'private',vault=FakeVault()),client_factory=factory,local_check=lambda config:None)
    assert '过期' in str(caught.value) and value['code'] not in str(caught.value)


def test_corrupt_private_pointer_cannot_read_arbitrary_config(tmp_path):
    private = tmp_path/'private'; private.mkdir()
    (private/'latest.json').write_text(json.dumps({'version':1,'connection_id':'../outside'}))
    with pytest.raises(desktop.ConnectorError): desktop.ConfigStore(private,vault=FakeVault()).latest()


def test_worker_keeps_exact_scope_and_stops_on_revocation_without_echoing_token(tmp_path):
    token = 'device-token-01234567890123456789'; config=connection(tmp_path,token=token)
    statuses=[]; executed=[]; calls=[]; stop=Event()
    identifier=str(uuid4())
    job={'id':identifier,'operation':'test','arguments':{},'library_type':'users','library_id':'0','collection_key':''}
    def handler(request):
        calls.append(request.url.path)
        assert request.headers['Authorization']=='Bearer '+token
        if request.url.path.endswith('/claim'):
            return httpx.Response(200,json={'job':job}) if len(calls)==1 else httpx.Response(401,json={'detail':token})
        assert request.url.path.endswith('/'+identifier+'/result')
        return httpx.Response(200,json={'accepted':True})
    factory=lambda **kwargs:httpx.Client(transport=httpx.MockTransport(handler),**kwargs)
    def execute(job, config, directory): executed.append((job,config)); return {'status':'connected'},None
    desktop.run_bridge(config,stop,statuses.append,client_factory=factory,executor=execute)
    assert executed[0][1]['connection_id']==config['connection_id']
    assert statuses[-1]=='revoked' and all(token not in status for status in statuses)
    assert len(calls)==3


def test_single_instance_blocks_a_second_assistant_and_releases(tmp_path):
    with desktop.SingleInstance(tmp_path/'app.lock'):
        with pytest.raises(desktop.ConnectorError):
            with desktop.SingleInstance(tmp_path/'app.lock'): pass
    with desktop.SingleInstance(tmp_path/'app.lock'): pass


@pytest.mark.skipif(os.name!='nt',reason='Windows DPAPI')
def test_real_dpapi_uses_current_user_with_no_plaintext_fallback(tmp_path):
    store=desktop.ConfigStore(tmp_path/'private')
    config=connection(tmp_path)
    store.save(config)
    assert store.latest()==config
    assert config['token'].encode() not in (tmp_path/'private/configs'/f"{config['connection_id']}.json").read_bytes()


def test_self_check_dispatches_before_profile_store_gui_or_network(tmp_path,monkeypatch):
    for name in ('discover_storage','default_store_root','launch_state'):
        monkeypatch.setattr(desktop,name,lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('Profile access during self-check')))
    result=tmp_path/'self-check.json'
    assert desktop.main(['--self-check','--result',str(result)])==0
    assert json.loads(result.read_text())['status']=='ok'


def test_new_valid_bundle_recovers_from_a_corrupt_old_local_pointer(tmp_path):
    store=desktop.ConfigStore(tmp_path/'private',vault=FakeVault())
    store.root.mkdir();(store.root/'latest.json').write_text('{invalid')
    bundle=bootstrap();folder=tmp_path/'client';folder.mkdir()
    (folder/desktop.BOOTSTRAP_NAME).write_text(json.dumps(bundle))
    state=desktop.launch_state(folder,store,now=1000)
    assert state.bootstrap['pairing_id']==bundle['pairing_id'] and not state.error


def test_close_during_local_check_prevents_a_late_pair_request(tmp_path):
    stop=Event();calls=[]
    def local(config):stop.set()
    def factory(**kwargs):calls.append(kwargs);raise AssertionError('Late network')
    with pytest.raises(desktop.ConnectorError,match='取消'):
        desktop.pair_device(bootstrap(),[tmp_path],approved=True,store=desktop.ConfigStore(tmp_path/'private',vault=FakeVault()),
                            client_factory=factory,local_check=local,stop=stop)
    assert not calls


def test_worker_never_uploads_an_executor_path_outside_its_temporary_directory(tmp_path):
    secret=tmp_path/'private.txt';secret.write_text('not allowed')
    config=connection(tmp_path);claims=0;results=[]
    def handler(request):
        nonlocal claims
        if request.url.path.endswith('/claim'):
            claims+=1
            return httpx.Response(401) if claims>1 else httpx.Response(200,json={'job':{'id':str(uuid4())}})
        assert not request.url.path.endswith('/file')
        results.append(json.loads(request.content));return httpx.Response(200,json={'accepted':True})
    desktop.run_bridge(config,Event(),lambda status:None,
        client_factory=lambda **kwargs:httpx.Client(transport=httpx.MockTransport(handler),**kwargs),
        executor=lambda *args:({'filename':'private.pdf'},secret))
    assert results==[{'failed':True}]


def test_missing_zotero_status_does_not_turn_back_to_ready_on_an_empty_claim(tmp_path):
    config=connection(tmp_path);claims=0;statuses=[];stop=Event()
    def handler(request):
        nonlocal claims
        if request.url.path.endswith('/claim'):
            claims+=1
            if claims==1:return httpx.Response(200,json={'job':{'id':str(uuid4())}})
            stop.set();return httpx.Response(200,json={'job':None})
        return httpx.Response(200,json={'accepted':True})
    desktop.run_bridge(config,stop,statuses.append,
        client_factory=lambda **kwargs:httpx.Client(transport=httpx.MockTransport(handler),**kwargs),
        executor=lambda *args:(_ for _ in ()).throw(ValueError('local unavailable')))
    assert 'zotero_unavailable' in statuses
    assert 'online' not in statuses[statuses.index('zotero_unavailable')+1:]


def test_pair_redirect_is_rejected_without_disclosing_remote_error_or_token(tmp_path):
    calls=[]
    def handler(request):
        calls.append(str(request.url));return httpx.Response(302,headers={'Location':'https://elsewhere.invalid/secret'})
    factory=lambda **kwargs:httpx.Client(transport=httpx.MockTransport(handler),**kwargs)
    with pytest.raises(desktop.ConnectorError) as caught:
        desktop.pair_device(bootstrap(),[tmp_path],approved=True,store=desktop.ConfigStore(tmp_path/'private',vault=FakeVault()),
                            client_factory=factory,local_check=lambda config:None)
    assert len(calls)==1 and 'secret' not in str(caught.value)
