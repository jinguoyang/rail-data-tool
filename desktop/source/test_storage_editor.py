import json
import zlib
import pyarrow as pa
import pyarrow.parquet as pq
import core,trends
from protocol_editor import save_protocol,Editor
from test_core import packet

def test_multifile_reopen_cache_and_protocol_change(tmp_path):
    sources=[]
    for i in range(2):
        path=tmp_path/f'{i}.parquet'; pq.write_table(pa.table({'data':[packet(bytes([i+1,0]))]*3}),path); sources.append(path)
    p=core.default_protocol(); p['messages']=[{'frequency':50,'signals':[{'id':'s','name':'test','type':'u8','byte_offset':0}]}]
    target=tmp_path/'a.railview'; core.import_files(sources,'data',p,target)
    db=core.open_db(target)
    assert db.execute('SELECT count(DISTINCT source),count(*) FROM packets').fetchone()[:]==(2,6)
    first,stats=trends.collect(db,['s'],'1=1',[]); assert stats['cache_misses']==6
    db.close(); db=core.open_db(target)
    second,stats=trends.collect(db,['s'],'1=1',[]); assert stats['cache_hits']==6 and first==second
    assert [x[1] for x in next(iter(second.values()))]==[1,1,1,2,2,2]
    db.close()
    p['messages'][0]['signals'][0]['scale']=10
    save_protocol(p,tmp_path/'edited.json'); loaded=core.load_protocol(tmp_path/'edited.json')
    other=tmp_path/'b.railview'; core.import_files(sources,'data',loaded,other); db=core.open_db(other)
    third,stats=trends.collect(db,['s'],'1=1',[])
    assert stats['cache_hits']==0 and next(iter(third.values()))[0][1]==10
    db.close()

def test_editor_applies_and_validates(monkeypatch):
    import tkinter as tk
    root=tk.Tk(); p=core.default_protocol(); p['messages']=[{'frequency':50,'signals':[{'id':'s','name':'old','type':'u8','byte_offset':0}]}]
    editor=Editor(root,p,lambda path:None); editor.tree.selection_set('0'); editor.select()
    editor.vars['name'].set('new'); editor.vars['remark'].set('备注'); editor.apply()
    assert editor.p['messages'][0]['signals'][0]['remark']=='备注'
    assert editor.p['messages'][0]['signals'][0]['name']=='new'
    assert p['messages'][0]['signals'][0]['name']=='old'
    from tkinter import simpledialog
    monkeypatch.setattr(simpledialog,'askstring',lambda *a,**k:'added signal')
    editor.tree.selection_set('0'); editor.select(); editor.add()
    assert len(editor.p['messages'][0]['signals'])==2
    assert 'id' not in editor.vars
    assert len(editor.p['messages'][0]['signals'][1]['id'])==32
    assert editor.p['messages'][0]['signals'][0]['id']=='s'
    errors=[]
    import protocol_editor
    monkeypatch.setattr(protocol_editor.messagebox,'showerror',lambda title,text,**kw:errors.append(text))
    editor.add()
    assert len(editor.p['messages'][0]['signals'])==2 and '重复' in errors[-1]
    editor.vars['name'].set('new');editor.apply()
    assert editor.p['messages'][0]['signals'][1]['name']=='added signal' and '重复' in errors[-1]
    core.validate_protocol(editor.p); editor.destroy(); root.destroy()
