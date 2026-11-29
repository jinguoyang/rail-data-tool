import tkinter as tk
import pyarrow as pa
import pyarrow.parquet as pq
import core
from app import App
from protocol_editor import Editor
from test_core import packet

def test_global_sort_and_source(tmp_path):
    paths=[]
    for n in range(2):
        p=tmp_path/f'{n}.parquet'; pq.write_table(pa.table({'data':[packet(millis=(0,50-n*10))]*3}),p); paths.append(p)
    dbpath=tmp_path/'a.railview';core.import_files(paths,'data',core.default_protocol(),dbpath)
    db=core.open_db(dbpath)
    _,rows=core.page(db,size=2,sort='id',descending=True)
    assert [r['id'] for r in rows]==[6,5] and rows[0]['source']==str(paths[1].resolve())
    _,rows=core.page(db,size=2,sort='time')
    assert rows[0]['id']==4
    db.close()

def test_header_details_all_fields():
    values=dict(core.header_details(packet()))
    assert len(values)==12
    assert values['项目编码']['value']=='PM196'
    assert values['原始车辆编码']['value']=='70'
    assert values['毫秒']['value']==136
    assert values['年']['value']==2026
    assert len(core.header_details(b'bad'))==12

def test_frequency_and_english_editor():
    root=tk.Tk(); p=core.default_protocol()
    p['messages']=[{'frequency':n,'signals':[{'id':str(n),'name':'中文','name_en':'English'+str(n),'type':'u8','byte_offset':2,'bit_offset':1}]} for n in (5,50)]
    e=Editor(root,p,lambda _:None)
    assert len(e.tree.get_children())==1 and e.rows['0'][0]['frequency']==5
    e.freq_box.current(2);e.refresh(); assert e.rows['0'][0]['frequency']==50
    e.tree.selection_set('0');e.select(); assert e.vars['name_en'].get()=='English50'
    assert e.tree['columns']==('pid','order','name','english','type','off','bit','location','subsystem','remark')
    e.destroy(); root.destroy()
