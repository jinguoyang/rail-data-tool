import json
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
import core,presets
from test_core import packet


def protocol():
    p=core.default_protocol();p['name']='线路';p['version']='v1';p['messages']=[{'protocol_id':'1','frequency':50,'package_order':1,'signals':[{'id':'s1','name':'速度','type':'u8','byte_offset':0},{'id':'s2','name':'状态','type':'u8','byte_offset':1}]}]
    return p


def test_presets_roundtrip_protocol_binding_and_update(tmp_path):
    store=presets.PresetStore(tmp_path/'presets');p=protocol()
    key=store.save('常用',p,['s1','s2']);assert len(store.listing()[0])==1
    data=presets.PresetStore(tmp_path/'presets').read(key)
    assert presets.resolve(data,p,{'s1':{},'s2':{}})==['s1','s2']
    changed=protocol();changed['messages'][0]['signals'][0]['byte_offset']=1
    with pytest.raises(ValueError,match='协议快照不同'):presets.resolve(data,changed,{'s1':{},'s2':{}})
    with pytest.raises(ValueError,match='不存在'):presets.resolve(data,p,{'s1':{}})
    with pytest.raises(ValueError,match='重复'):store.save('常用',p,['s1'])
    with pytest.raises(ValueError,match='重复'):store.save(' 常用 ',p,['s1'])
    store.save('常用',p,['s2'],key);assert store.read(key)['ids']==['s2']
    assert not list((tmp_path/'presets').glob('*.tmp'))
    store.delete(key);assert store.listing()==([],[])


def test_load_preset_updates_app_and_clears_old_chart(tmp_path,monkeypatch):
    import app as module
    monkeypatch.setattr(module,'BASE',tmp_path)
    raw=tmp_path/'a.parquet';pq.write_table(pa.table({'data':[packet(b'\x01\x02')]}),raw)
    p=protocol();p['vehicle_mapping']={'PM19670':{'vehicle_code':'1270','protocol_id':'1'}}
    path=tmp_path/'a.railview';core.import_files([raw],'data',p,path)
    a=module.App();a.load_analysis(path)
    try:
        key=a.preset_store.save('车速状态',a.active_protocol,['s1','s2'])
        a.trace_data={('s1','1270',50):[(1,2,1)]};a.apply_signal_preset(key)
        assert a.chosen==['s1','s2'] and a.trend_ids==['s1','s2'] and not a.trace_data
        assert '车速状态' in a.status.get()
    finally:a.close_app()


def test_old_header_presets_are_skipped_without_changing_file(tmp_path,monkeypatch):
    import app as module
    monkeypatch.setattr(module,'BASE',tmp_path);messages=[]
    monkeypatch.setattr(module.messagebox,'showinfo',lambda title,text,**kw:messages.append(text))
    raw=tmp_path/'a.parquet';pq.write_table(pa.table({'data':[packet(b'\x01\x02')]}),raw)
    p=protocol();path=tmp_path/'a.railview';core.import_files([raw],'data',p,path)
    a=module.App();a.load_analysis(path)
    try:
        a.catalog_filters.clear();a.refresh_catalog();assert '@frequency' not in a.catalog.get_children() and '@length' not in a.catalog.get_children()
        key=a.preset_store.save('旧组合',a.active_protocol,['@length','s1']);saved=a.preset_store.read(key)
        a.apply_signal_preset(key);assert a.chosen==['s1'] and messages and a.preset_store.read(key)==saved
        key=a.preset_store.save('仅包头',a.active_protocol,['@frequency']);a.apply_signal_preset(key)
        assert a.chosen==[] and '仅包含包头' in messages[-1]
    finally:a.close_app()
