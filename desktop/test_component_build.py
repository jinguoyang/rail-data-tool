import json
from pathlib import Path
import sys
import pytest
from component_build import prepare_manager


def test_unchanged_manager_reuses_exact_bytes_across_desktop_and_agent_versions(tmp_path,monkeypatch):
    desktop=tmp_path/'desktop'
    desktop.mkdir()
    (desktop/'manager.toml').write_text('[manager]\nversion="2.1.18"\n',encoding='utf8')
    target=tmp_path/'dist'
    target.mkdir()
    (target/'component-versions.json').write_text(json.dumps({'desktop':'2.1.18','agent':'2.1.18','manager':'2.1.18'}))
    (target/'agent-manager.jar').write_bytes(b'published management artifact')
    monkeypatch.setattr('component_build.subprocess.run',lambda *a,**k:pytest.fail('Unchanged manager must not rebuild'))
    first=prepare_manager(desktop,target,'2.1.18')
    assert first.read_bytes()==b'published management artifact'
    (target/'agent-manager.jar').unlink()
    assert prepare_manager(desktop,target,'3.0.0').read_bytes()==first.read_bytes()


def test_manager_version_change_builds_new_artifact_once(tmp_path,monkeypatch):
    desktop=tmp_path/'desktop'
    desktop.mkdir()
    (desktop/'manager.toml').write_text('[manager]\nversion="2.1.19"\n',encoding='utf8')
    calls=[]
    def build(args,**kwargs):
        calls.append(args)
        if args[0]==sys.executable:
            Path(args[3]).write_bytes(b'new helper')
    monkeypatch.setattr('component_build.subprocess.run',build)
    artifact=prepare_manager(desktop,tmp_path/'dist','2.1.18')
    assert artifact.read_bytes()==b'new helper'
    assert len(calls)==2
    assert prepare_manager(desktop,tmp_path/'dist','2.1.18')==artifact
    assert len(calls)==2


def test_windows_resource_allows_independent_agent_version(tmp_path,monkeypatch):
    import importlib.util
    spec=importlib.util.spec_from_file_location('component_app_version',Path(__file__).parent/'source'/'app_version.py')
    app_version=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app_version)
    monkeypatch.setattr(app_version,'read_version',lambda:'2.1.19')
    pom=tmp_path/'pom.xml'
    pom.write_text('<project><version>2.1.18</version></project>')
    assert app_version.prepare_windows_version(pom,tmp_path/'version.txt')=='2.1.19'
    assert '2.1.19' in (tmp_path/'version.txt').read_text('utf8')
