import copy
import pytest
from workspace import Workspace
from test_header_form import PRESETS


def test_name_uniqueness_for_creation_and_rename(tmp_path):
    workspace=Workspace(tmp_path)
    a=workspace.save_line('Line A');b=workspace.save_line('Line B')
    for name,key in [(' line a ',None),('Ｌｉｎｅ Ａ',b)]:
        with pytest.raises(ValueError,match='重复'):workspace.save_line(name,key=key)
    assert workspace.save_line('Renamed',key=a)==a
    assert workspace.get('line',b)['name']=='Line B'
    site=dict(name='Agent',mode='ssh',host='one',ssh_port='22',directory='/data/agent')
    workspace.register_site('old-agent',site)
    with pytest.raises(ValueError,match='重复'):
        workspace.register_site('other-agent',dict(site,host='two',name='ＡＧＥＮＴ'))
    workspace.register_site('second-agent',dict(site,host='two',name='second'))
    with pytest.raises(ValueError,match='重复'):
        workspace.register_site('second-agent',dict(site,host='two'),replace=True)
    assert workspace.get('site','second-agent')['name']=='second'
    header=dict(name='Header',rule=copy.deepcopy(PRESETS['shenzhen12']['rule']))
    h,_=workspace.store_header_definition(header)
    changed=copy.deepcopy(header);changed['rule']['vehicle']['offset']+=1
    with pytest.raises(ValueError,match='重复'):workspace.store_header_definition(changed)
    with pytest.raises(ValueError,match='重复'):workspace.store_header_definition(changed,h)
    changed['name']='Another header';other,_=workspace.store_header_definition(changed)
    with pytest.raises(ValueError,match='重复'):workspace.store_header_definition(dict(changed,name='Header'),other)
    assert workspace.get('header',other)['name']=='Another header'
    assert workspace.store_header_definition(header)[0]==h


def test_protocol_family_keeps_versions_without_cross_line_name_collision(tmp_path):
    import core
    workspace=Workspace(tmp_path)
    a=workspace.save_line('Line A');b=workspace.save_line('Line B')
    h,_=workspace.store_header_definition(dict(name='Header',rule=PRESETS['shenzhen12']['rule']))
    p=core.default_protocol();p.update(name='Protocol',version='1')
    old=workspace.save_protocol(p,a,h)
    p['version']='2';new=workspace.save_protocol(p,a,h)
    assert new!=old
    with pytest.raises(ValueError,match='重复'):workspace.save_protocol(p,b,h)
    p['messages']=[dict(frequency=50,signals=[dict(id='new',name='new',type='u8',byte_offset=0)])]
    with pytest.raises(ValueError,match='版本重复'):workspace.save_protocol(p,a,h)
    assert len(workspace.listing('protocol_index'))==2
