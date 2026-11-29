from types import SimpleNamespace
import threading
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
import core
import trends
from test_core import packet

def test_cursor_uses_full_samples_and_preserves_duplicates():
    s=trends.Series({('a','v',50):[(0,1,1),(500,2,2),(500,3,3),(1000,4,4)],
                     ('b','v',20):[(0,0,5),(400,1,6),(800,None,7)]})
    stamp,values=s.at(510)
    assert stamp==500 and len(values[('a','v',50)])==2
    assert values[('b','v',20)]==[]
    assert s.at(-100)[0]==0 and s.at(100000)[0]==1000

def test_multisignal_single_scan_and_cancel(tmp_path):
    source=tmp_path/'raw.parquet'; pq.write_table(pa.table({'data':[packet(b'\x01\x02'),packet(b'\x00\x03')]}),source)
    p=core.default_protocol(); p['messages']=[{'frequency':50,'signals':[
        {'id':'digital','type':'bool','byte_offset':0,'bit_offset':0},
        {'id':'analog','type':'u8','byte_offset':1}]}]
    path=tmp_path/'analysis.railview'; core.import_files([source],'data',p,path)
    import sqlite3
    with sqlite3.connect(path) as writer:
        writer.execute('UPDATE packets SET epoch_ms=epoch_ms+3000 WHERE id=2')
    db=core.open_db(path)
    data,stats=trends.collect(db,['digital','analog'],'1=1',[])
    assert stats['numeric']==4 and stats['errors']==0
    first,second=[p[0] for p in data[('digital','70',50)]]
    assert stats['gaps']=={('70',50):[(first,second)]}
    assert [x[1] for x in data[('digital','70',50)]]==[1,0]
    assert [x[1] for x in data[('analog','70',50)]]==[2,3]
    assert stats['missing'] == 0
    cancel=threading.Event(); cancel.set()
    with pytest.raises(InterruptedError): trends.collect(db,['analog'],'1=1',[],cancel)
    db.close()

def test_digital_classification_and_envelope():
    assert trends.is_digital({'type':'bool'})
    assert not trends.is_digital({'type':'u16'})
    pts=[(i,1000 if i==431 else 0,i) for i in range(5000)]
    assert max(x[1] for x in trends.envelope(pts))==1000
    sparse = [(i, 1000 if i == 431 else (1 if i % 3 == 0 else None), i) for i in range(5000)]
    assert max(x[1] for x in trends.envelope(sparse)) == 1000

def test_collect_excludes_other_packet_groups_and_vehicles(tmp_path):
    source = tmp_path / 'raw.parquet'
    def frame(train, frequency, millisecond, payload):
        raw = bytearray(packet(payload, train=train, millis=divmod(millisecond, 256)))
        raw[3:6] = frequency.to_bytes(3, 'big')
        return bytes(raw)
    pq.write_table(pa.table({'data': [
        frame(b'24', 50, 0, b'\x01'), frame(b'24', 100, 100, b'\x02'),
        frame(b'24', 50, 200, b'\x03'), frame(b'25', 50, 300, b'\x04')]}), source)
    protocol = core.default_protocol()
    protocol['messages'] = [{'frequency': 50, 'signals': [{'id': 's', 'type': 'u8', 'byte_offset': 0}]}]
    path = tmp_path / 'analysis.railview'
    core.import_files([source], 'data', protocol, path)
    with core.open_db(path) as db:
        traces, stats = trends.collect(db, ['s'], 'train=?', ['24'])
    assert stats['rows'] == 3 and stats['missing'] == 0
    assert list(traces) == [('s', '24', 50)]
    assert [sample[1] for sample in traces['s', '24', 50]] == [1, 3]


def test_canvas_pan_zoom_hover():
    import tkinter as tk
    root=tk.Tk(); root.geometry('1100x700')
    c=trends.TrendCanvas(root); c.pack(fill='both',expand=True)
    traces={('a','v',50):[(i*500,i%10,i+1) for i in range(100)],
            ('b','v',50):[(i*500,i%2,i+101) for i in range(100)]}
    c.set_data(traces,{'a':{'name':'analog','type':'u16'},'b':{'name':'digital','type':'bool'}})
    root.update(); c.redraw()
    assert len(c.coords)==200
    assert len(c.find_all())>200
    event=SimpleNamespace(x=500,y=200,delta=120)
    c.zoom(event); before=c.bounds(); assert before[1]-before[0]<49500
    c.press(event); c.drag(SimpleNamespace(x=450,y=200)); c.release(SimpleNamespace(x=450,y=200))
    assert c.bounds()!=before
    c.hover(event); assert c.find_withtag('hover')
    c.press(event); c.release(event); assert c.pinned
    c.reset(); assert c.bounds()==(0,49500)
    root.destroy()


def test_chart_navigation_visibility_and_jump():
    import tkinter as tk
    root=tk.Tk();root.geometry('1000x600');opened=[]
    c=trends.TrendCanvas(root,on_packet=opened.append);c.pack(fill='both',expand=True)
    data={('a','v1',50):[(i*500,i,i+1) for i in range(20)],('b','v2',50):[(i*500,i%2,i+101) for i in range(20)]}
    c.set_data(data,{'a':{'name':'speed','type':'u16'},'b':{'name':'door','type':'bool'}});root.update();c.redraw()
    original=c.signal_colors.copy();c.set_visible({('b','v2',50)});assert list(c.series.traces)==[('b','v2',50)] and c.signal_colors==original
    assert c.jump(1240)==1000 and c.last_stamp==1000 and c.pinned
    c.reset();c.box_zoom=True;lo,hi=c.bounds();p=SimpleNamespace(x=c.left+100,y=100);q=SimpleNamespace(x=c.left+350,y=100)
    c.press(p);c.drag(q);c.release(q);assert c.bounds()[1]-c.bounds()[0]<hi-lo
    c.open_packet(SimpleNamespace(x=0,y=0));assert not opened
    c.set_visible(set());assert not c.series.timeline
    root.destroy()


def test_app_trend_navigation(tmp_path,monkeypatch):
    import app as module
    monkeypatch.setattr(module,'BASE',tmp_path)
    src=tmp_path/'gui.parquet';pq.write_table(pa.table({'data':[packet()]*2}),src)
    target=tmp_path/'gui.railview';core.import_files([src],'data',core.default_protocol(),target)
    a=module.App();a.load_analysis(target)
    try:
        key=('x','70',50);a.trace_data={key:[(1000,1,1),(1500,2,2)]};a.chart.set_data(a.trace_data,{'x':{'name':'速度','type':'u16'}});a.update();a.chart.redraw()
        a.jump_chart(a.chart,'1970-01-01 08:00:01.490');assert a.chart.last_stamp==1500
        a.trend_packet(2);assert a.packet_tree.selection()==('2',)
    finally:a.close_app()


def test_toggle_legend_keeps_hidden_signals_clickable():
    import tkinter as tk
    root=tk.Tk();root.geometry('1000x600');c=trends.TrendCanvas(root);c.pack(fill='both',expand=True)
    data={('a','v1',50):[(0,1,1),(500,2,2)],('b','v1',50):[(0,0,1),(500,1,2)]}
    c.set_data(data,{'a':{'name':'speed','type':'u16'},'b':{'name':'door','type':'bool'}});root.update();c.redraw()
    def click(fid):
        item=next(i for i in c.find_withtag('signal_legend') if fid in c.itemcget(i,'text'))
        x1,y1,x2,y2=c.bbox(item);c.event_generate('<ButtonPress-1>',x=(x1+x2)//2,y=(y1+y2)//2);c.event_generate('<ButtonRelease-1>',x=(x1+x2)//2,y=(y1+y2)//2);root.update()
    click('speed');assert ('a','v1',50) not in c.visible_keys
    item=next(i for i in c.find_withtag('signal_legend') if 'speed' in c.itemcget(i,'text'));assert c.itemcget(item,'fill')=='#999999'
    click('door');assert not c.visible_keys and len(c.find_withtag('signal_legend'))==2
    click('speed');assert ('a','v1',50) in c.visible_keys
    root.destroy()


def test_trend_single_vehicle(tmp_path,monkeypatch):
    import app as module,time,sqlite3
    monkeypatch.setattr(module,'BASE',tmp_path)
    source=tmp_path/'raw.parquet';pq.write_table(pa.table({'data':[packet(b'\x01'),packet(b'\x02')]}),source)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':'s','name':'speed','type':'u8','byte_offset':0}]}]
    path=tmp_path/'v.railview';core.import_files([source],'data',p,path)
    db=sqlite3.connect(path);db.execute("update packets set train='v1' where id=1");db.execute("update packets set train='v2' where id=2");db.commit();db.close()
    a=module.App();a.load_analysis(path)
    try:
        a.train.set('v1,v2');a.apply_filter();assert set(a.trend_vehicle_box['values'])=={'v1','v2'}
        a.trend_ids=['s'];a.trend_vehicle.set('v2');a.plot();deadline=time.monotonic()+20
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.01)
        assert not a.busy and a.trace_data and {k[1] for k in a.trace_data}=={'v2'} and a.train.get()=='v1,v2'
    finally:a.close_app()


def test_multiple_filters_scope_and_layout(tmp_path,monkeypatch):
    import app as module,sqlite3
    monkeypatch.setattr(module,'BASE',tmp_path)
    source=tmp_path/'raw.parquet';pq.write_table(pa.table({'data':[packet()]*4}),source)
    path=tmp_path/'v.railview';core.import_files([source],'data',core.default_protocol(),path)
    db=sqlite3.connect(path)
    for i,(vehicle,freq) in enumerate([('v1',50),('v2',50),('v3',100),('v2',100)],1):db.execute('update packets set train=?,frequency=? where id=?',(vehicle,freq,i))
    db.commit();db.close();a=module.App();a.load_analysis(path)
    try:
        assert a.total == 4 and not a.trend_vehicle.get()
        assert '4 / 4 个报文' in a.summary.get()
        a.train.set('v1,v2');a.frequency.set('50,100');a.apply_filter()
        assert a.total==3 and tuple(a.trend_vehicle_box['values'])==('v1','v2')
        a.train.set('v3');a.frequency.set('100');a.apply_filter();assert a.total==1 and a.trend_vehicle.get()=='v3'
        a.reset_filter();assert a.total==4 and len(a.trend_vehicle_box['values'])==3
        a.train.set('v1,v2');a.frequency.set('50');a.apply_filter();assert a.total==2
        for panel in (a.filterbar, a.catalog_filters):
            assert panel.winfo_manager() == 'pack'
        assert a.train.get() == 'v1,v2' and a.frequency.get() == '50'
        a.chosen = ['fixture-first', 'fixture-second']
        a.chosen_list.insert('end', 'fixture-first', 'fixture-second')
        a.chosen_list.selection_set(1)
        a.show_chosen_trends()
        assert a.tabs.select() == str(a.trends_tab) and a.trend_ids == ['fixture-second']
        footer = next(w for w in a.chosen_list.master.winfo_children() if w.pack_info().get('side') == 'bottom')
        assert {'移除', '扫描信号异常', '保存组合', '加载 / 管理组合', '查看所选趋势'} == {
            w.cget('text') for row in footer.winfo_children() for w in row.winfo_children()
        }
    finally:a.close_app()


def test_export_after_trend_and_invalidation(tmp_path,monkeypatch):
    import app as module,time,sqlite3,csv
    monkeypatch.setattr(module,'BASE',tmp_path)
    src=tmp_path/'raw.parquet';pq.write_table(pa.table({'data':[packet(b'\x00'),packet(b'\x01')]}),src)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':'s','name':'状态','type':'u8','byte_offset':0},{'id':'extra','name':'其他关注项','type':'u8','byte_offset':0}]}]
    target=tmp_path/'a.railview';core.import_files([src],'data',p,target)
    db=sqlite3.connect(target);db.execute("update packets set train='v1' where id=1");db.execute("update packets set train='v2' where id=2");db.commit();db.close()
    a=module.App();a.load_analysis(target)
    def wait():
        end=time.monotonic()+20
        while a.busy and time.monotonic()<end:a.update();time.sleep(.01)
        assert not a.busy
    try:
        a.train.set('v1,v2');a.apply_filter();a.chosen=['s','extra'];a.trend_ids=['s'];a.trend_vehicle.set('v1')
        assert a.export_button.instate(['disabled']);a.plot();wait();assert not a.export_button.instate(['disabled'])
        a.chart.toggle_signal('s')
        output=tmp_path/'signals.csv';monkeypatch.setattr(module.filedialog,'asksaveasfilename',lambda **kw:str(output));a.export();wait()
        with output.open(encoding='utf-8-sig',newline='') as f:rows=list(csv.reader(f))
        assert len(rows)==2 and rows[1][2]=='v1' and rows[1][-1]=='0'
        assert len(rows[0])==13 and '[s]' in rows[0][-1]
        a.trend_vehicle.set('v2');assert a.export_button.instate(['disabled'])
        a.plot();wait();assert not a.export_button.instate(['disabled']);a.apply_filter();assert a.export_button.instate(['disabled'])
    finally:a.close_app()


def test_time_gap_summary_and_canvas_switch():
    import tkinter as tk
    from types import SimpleNamespace

    assert not trends.is_time_gap(50,750)
    assert trends.is_time_gap(50,751)
    root=tk.Tk()
    try:
        chart=trends.TrendCanvas(root,width=800,height=400)
        chart.pack()
        root.update()
        key=('s','v1',50)
        name = '需要自动换行的超长模拟量信号名称' * 4
        chart.set_data({key:[(1000,1,1),(1500,2,2),(2000,None,4),(4500,3,3)]},
                       {'s':{'name':name,'type':'u8'}},{key[1:]:[(1500,4500)]})
        legend, = chart.find_withtag('signal_legend')
        x0, y0, x1, y1 = chart.bbox(legend)
        assert x1 < chart.left and y1 - y0 > 24 and name in chart.itemcget(legend, 'text')
        assert len(chart.coords) == 3
        initial_lines=sum(chart.type(item)=='line' for item in chart.find_all())
        assert not chart.find_withtag('data_gap')
        chart.set_show_gaps(True)
        assert chart.find_withtag('data_gap')
        assert sum(chart.type(item)=='line' for item in chart.find_all())==initial_lines
        x=chart.left+(3000-1000)/(4500-1000)*(chart.right-chart.left)
        chart.hover(SimpleNamespace(x=x,y=120))
        assert chart.hover_id is None
        assert any('3.000 秒' in chart.itemcget(item,'text')
                   for item in chart.find_withtag('hover') if chart.type(item)=='text')
        chart.set_show_gaps(False)
        assert not chart.find_withtag('data_gap')
        assert sum(chart.type(item)=='line' for item in chart.find_all())==initial_lines
    finally:
        root.destroy()
