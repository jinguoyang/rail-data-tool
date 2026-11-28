from zipfile import ZipFile
import pytest
import agent_update as update

class Agent:
    key='fixture'
    site={'mode':'ssh','directory':'/data/agent','ssh_auth':'密码'}
    def __init__(self, tasks=None):self.tasks=tasks or [];self.closed=False
    def api(self, path, **kwargs):assert path=='/api/tasks';return self.tasks
    def close(self):self.closed=True
    def configuration(self, **kwargs):return {'version':'2.1.23'}

def bundle(base):
    with ZipFile(base/'agent-package.zip','w') as z:z.writestr('rail-data-agent-2.1.23.jar',b'fixture')

def test_current_newer_and_missing_bundle_do_not_access_server(tmp_path,monkeypatch):
    agent=Agent()
    monkeypatch.setattr(update,'operate',lambda *a,**kw:pytest.fail('unneeded upgrade'))
    assert update.ensure_current(agent,{'version':'2.1.18'},tmp_path)[1]==''
    bundle(tmp_path)
    for release in ('2.1.23','2.1.24'):
        assert update.ensure_current(agent,{'version':release},tmp_path)==({'version':release},'')

def test_busy_tasks_or_downloads_defer_and_idle_upgrade_verifies_result(tmp_path,monkeypatch):
    bundle(tmp_path);old={'version':'2.1.18'};calls=[]
    monkeypatch.setattr(update.windows_credentials,'read',lambda key:'test-secret')
    def operate(site, secret, action, **kwargs):
        assert secret=='test-secret' and action=='upgrade'
        assert kwargs['initial']['version']=='2.1.23' and kwargs['initial']['sha256']
        calls.append(kwargs);return {'deferred':len(calls)==1}
    monkeypatch.setattr(update,'operate',operate)
    for state in ('QUEUED','RUNNING','CANCELLING'):
        assert '稍后重试' in update.ensure_current(Agent([{'state':state}]),old,tmp_path)[1]
    assert not calls
    agent=Agent([{'state':'SUCCEEDED'}])
    assert '稍后重试' in update.ensure_current(agent,old,tmp_path)[1] and not agent.closed
    assert update.ensure_current(agent,old,tmp_path)==({'version':'2.1.23'},'') and agent.closed
    agent.configuration=lambda **kwargs:old
    with pytest.raises(ValueError,match='核验失败'):update.ensure_current(agent,old,tmp_path)

def test_unmanaged_connection_explains_update_limit_and_errors_propagate(tmp_path,monkeypatch):
    bundle(tmp_path);agent=Agent();agent.site={'mode':'http'}
    assert 'SSH' in update.ensure_current(agent,{'version':'2.1.18'},tmp_path)[1]
    agent.site=Agent.site
    monkeypatch.setattr(update.windows_credentials,'read',lambda key:'secret')
    def failed(*a,**kwargs):raise ValueError('升级失败，已回退')
    monkeypatch.setattr(update,'operate',failed)
    with pytest.raises(ValueError,match='已回退'):update.ensure_current(agent,{'version':'2.1.18'},tmp_path)
