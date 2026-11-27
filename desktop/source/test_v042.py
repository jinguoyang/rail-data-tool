from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
import pyarrow as pa
import pyarrow.parquet as pq
import core, trends
from app import App
from datetime_picker import DateTimePicker
from test_core import packet

def children(widget):
    for child in widget.winfo_children():
        yield child
        yield from children(child)

def test_many_vehicle_traces_and_hover(tmp_path):
    source=tmp_path/'many.parquet'
    pq.write_table(pa.table({'data':[packet(bytes([i,1,2]),train=str(i).encode()) for i in range(12)]}),source)
    p=core.default_protocol(); p['messages']=[{'frequency':50,'signals':[{'id':str(i),'type':'u8','byte_offset':i} for i in range(3)]}]
    path=tmp_path/'many.railview';core.import_files([source],'data',p,path);db=core.open_db(path)
    data,stats=trends.collect(db,['0','1','2'],'1=1',[])
    assert len(data)==36 and stats['numeric']==36
    root=tk.Tk();root.geometry('1100x700');c=trends.TrendCanvas(root);c.pack(fill='both',expand=True)
    c.set_data(data,core.Decoder(p).fields);root.update();c.redraw()
    assert len(c.coords)==36 and len(set(c.colors.values()))==3
    c.hover(SimpleNamespace(x=500,y=220))
    texts=[c.itemcget(i,'text') for i in c.find_all() if c.type(i)=='text']
    assert all(any('● '+fid in line for line in texts) for fid in ('0','1','2'))
    assert c.find_withtag('hover')
    root.destroy();db.close()

def test_report_columns_and_sort(tmp_path):
    source=tmp_path/'test.parquet';pq.write_table(pa.table({'data':[packet(),packet()]}),source)
    path=tmp_path/'test.railview';core.import_files([source],'data',core.default_protocol(),path)
    a=App();assert a.chosen==[]
    a.load_analysis(path);assert a.chosen==[] and a.trend_ids==[]
    a.update();a.after(400,a.quit);a.mainloop()
    a.tabs.select(a.packet_tab);a.update()
    assert a.packet_tree.winfo_ismapped() and a.packet_tree.winfo_height()>100
    assert 100<=a.packet_vertical.sashpos(0)<=a.packet_vertical.winfo_height()-100
    assert 'v1' not in a.packet_tree['columns'] and 'row' in a.packet_tree['columns']
    assert a.packet_tree.heading('time','text')=='时间 ▲'
    a.sort_packets('row');a.sort_packets('row')
    assert a.packet_tree.heading('row','text')=='源行 ▼'
    assert a.packet_tree.heading('time','text')=='时间'
    assert a.packet_tree.get_children()[0]=='2'
    a.show_packet(2);assert '源行' not in a.packet_note.get()
    assert len(a.field_tree.get_children())==12
    assert a.start_picker.default.startswith('2026-09-16')
    a.db.close();a.destroy()

def test_datetime_picker_choose_and_clear():
    root=tk.Tk();v=tk.StringVar(value='2024-02-29 23:59:59.999');p=DateTimePicker(root,v);p.pack()
    p.open();win=next(w for w in p.winfo_children() if isinstance(w,tk.Toplevel))
    next(w for w in children(win) if isinstance(w,ttk.Button) and w.cget('text')=='确定').invoke()
    assert v.get()=='2024-02-29 23:59:59.999'
    p.open();win=next(w for w in p.winfo_children() if isinstance(w,tk.Toplevel))
    next(w for w in children(win) if isinstance(w,ttk.Button) and w.cget('text')=='清空').invoke()
    assert v.get()==''
    p.configure(state='disabled');assert str(p.button['state'])=='disabled'
    p.configure(state='normal');assert str(p.entry['state'])=='readonly'
    root.destroy()
