"""Regression tests for multi-line packet decoding and protocol management."""
import json
from pathlib import Path
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
import core
from transforms import transform


def make_frame(fmt):
    if fmt=='sz3':
        raw=bytearray(100);raw[:3]=bytes.fromhex('aaabac');raw[3:6]=bytes.fromhex('000032')
        raw[6:12]=b'\x00PMA01';raw[12:18]=b'\x00\x000385';raw[22:24]=b'\x00\x01'
        raw[24:32]=bytes([25,12,25,16,59,7,9,16]);raw[32:34]=b'\x00\x30';raw[34]=127
        return bytes(raw)+b'\x12\x34\xba\xbb\xbc\n'
    raw=bytearray(100);raw[:6]=bytes.fromhex('aaabacaaaaaa');raw[6:12]=b'\x00\x00\x00\x0011';raw[12:18]=b'\x00\x00\x00\x0022'
    raw[18:20]=(77).to_bytes(2,'little');raw[28:35]=bytes([23,4,19,13,21,32,4]);raw[49]=200
    return bytes(raw)+b'\x00\xba\xbb\xbc'

@pytest.mark.parametrize('fmt,project,vehicle,epoch,offset,value',[
    ('sz3','PMA01','0385','2025-12-25 16:59:07.916',1,127),
    ('sz6','11','22','2023-04-19 13:21:32.400',0,200),
])
def test_packet_group_and_raw_preservation(tmp_path,fmt,project,vehicle,epoch,offset,value):
    packet=make_frame(fmt);source=tmp_path/'input.parquet';pq.write_table(pa.table({'data':[packet]}),source)
    p=core.default_protocol();p.update(format=fmt,vehicle_mapping={project+vehicle:{'protocol_id':'89','vehicle_code':'CAR'}})
    p['messages']=[{'protocol_id':'89','frequency':50,'package_order':n,'signals':[{'id':str(n),'type':'u8','byte_offset':offset}]} for n in (0,1)]
    result=core.import_files([source],'data',p,tmp_path/'a.railview')
    db=core.open_db(tmp_path/'a.railview');row=db.execute('select * from packets').fetchone()
    import zlib
    assert zlib.decompress(row['raw'])==packet and row['time']==epoch and row['train']=='CAR'
    values,errors=core.Decoder(p).decode(packet,['0','1'])
    assert not errors and values['0']['value']==value and '1' not in values
    if fmt=='sz3':assert row['status']=='长度待核对' and result['errors']==1
    db.close()


def test_unsupported_script_and_java_arithmetic():
    with pytest.raises(ValueError,match='脚本'):core.decode_field(b'\x01',{'type':'u8','byte_offset':0,'unavailable_script':'bad'})
    assert transform('result = String.valueOf(value /10+770);',-19)==(769,'769')
    assert transform('result = String.format("%d.%d", value / 10, value % 10);',19)==('1.9','1.9')
    assert transform('result=String.format("V%03dD%d",(value>>8) & 0x00FF,value & 0x00FF);',0x201)==('V002D1','V002D1')


def test_filters_pagination_and_protocol_persistence(tmp_path,monkeypatch):
    import app as module
    from protocol_editor import Editor
    p=core.default_protocol();p['name']='线路';p['version']='v1'
    p['messages']=[{'protocol_id':'1','frequency':50,'package_order':0,'signals':[{'id':str(i),'name':'信号'+str(i),'type':'u8','byte_offset':i,'location':'0','subsystem':'VCU','remark':'说明'} for i in range(550)]}, {'protocol_id':'2','frequency':5,'package_order':1,'signals':[{'id':'other','type':'u8','byte_offset':3,'location':'1','subsystem':'TCMS'}]}]
    source=tmp_path/'source.json';source.write_text(json.dumps(p,ensure_ascii=False),'utf-8');monkeypatch.setattr(module,'BASE',tmp_path)
    a=module.App();a.use_protocol(source,('1',50));assert len(a.protocol['messages'])==1
    assert len(a.workspace.listing('protocol_index'))==1
    a.use_protocol(source);assert len(a.workspace.listing('protocol_index'))==1
    assert not a.chosen and not a.catalog.exists('@length')
    filters=a.catalog_filters;filters.vars['protocol_id'].set('1');filters.vars['frequency'].set('500 ms（编码 50）');filters.vars['package_order'].set('0');filters.vars['location'].set('0');filters.vars['subsystem'].set('VCU');filters.minimum.set('545');filters.maximum.set('549');a.refresh_catalog()
    assert len(a.catalog.get_children())==5
    filters.minimum.set('');filters.maximum.set('');a.refresh_catalog();a.move_catalog(1);assert len(a.catalog.get_children())==50
    e=Editor(a,p,lambda _:None);e.filters.vars['protocol_id'].set('1');e.filters.vars['frequency'].set('500 ms（编码 50）');e.filters.vars['package_order'].set('0');e.filters.minimum.set('545');e.filters.maximum.set('549');e.refresh()
    assert len(e.tree.get_children())==5 and e.tree.set(e.tree.get_children()[0],'remark')=='说明'
    assert {'scale','bias','length','bit_offset'} <= set(e.vars)
    e.destroy();a.close_app()

def test_raw_and_parsed_values_cache_and_export(tmp_path):
    import csv,trends
    from test_core import packet
    source=tmp_path/'input.parquet';pq.write_table(pa.table({'data':[packet(b'\x14')]}),source)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':'s','type':'u8','byte_offset':0,'transform_script':'result = String.format("%.1f", value * 0.5);'}]}]
    target=tmp_path/'a.railview';core.import_files([source],'data',p,target);db=core.open_db(target)
    decoded,ds=trends.collect(db,['s'],'1=1',[],mode='parsed');raw,rs=trends.collect(db,['s'],'1=1',[],mode='raw')
    assert next(iter(decoded.values()))[0][1]==10 and next(iter(raw.values()))[0][1]==20
    assert ds['cache_misses']==1 and rs['cache_misses']==1
    _,again=trends.collect(db,['s'],'1=1',[],mode='raw');assert again['cache_hits']==1
    core.export_csv(db,tmp_path/'raw.csv','1=1',[],['s'],mode='raw')
    with (tmp_path/'raw.csv').open(encoding='utf-8-sig',newline='') as f: rows=list(csv.reader(f))
    assert rows[0][-1].endswith('(原始值)') and rows[1][-1]=='20'
    db.close()

def test_many_signals_independent_axis_scroll():
    import tkinter as tk,trends
    root=tk.Tk();root.geometry('1000x600'); selected=[]
    chart=trends.TrendCanvas(root,on_packet=selected.append);chart.pack(fill='both',expand=True)
    fields={str(i):{'name':'S'+str(i),'type':'u8'} for i in range(32)}
    data={(str(i),'v',50):[(0,i,100+i),(100,i+1,200+i)] for i in range(32)}
    chart.set_data(data,fields);chart.set_axis_mode('independent');root.update();chart.redraw()
    assert float(chart.cget('scrollregion').split()[3])>chart.winfo_height()
    chart.yview_moveto(1);root.update()
    x,y,pid=chart.coords[-1]
    from types import SimpleNamespace
    chart.open_packet(SimpleNamespace(x=x,y=y-chart.canvasy(0)))
    assert selected==[pid]
    root.destroy()

def test_two_packets_in_one_row_preserve_bytes_and_order(tmp_path):
    from test_delivery import make_frame
    p=core.default_protocol();p['format']='sz3'
    raw=make_frame('sz3');second=bytearray(raw);second[22]=1;joined=raw+second
    parts=list(core.split_packets(joined,'sz3'))
    assert len(parts)==2 and b''.join(x[1] for x in parts)==joined
    assert [core.parse_header(x[1],'sz3')['package_order'] for x in parts]==[0,1]

def test_wrong_protocol_group_is_reported_and_raw_preserved(tmp_path):
    import zlib
    raw=make_frame('sz3');src=tmp_path/'input.parquet';pq.write_table(pa.table({'data':[raw]}),src)
    p=core.default_protocol();p.update(format='sz3',vehicle_mapping={'PMA010385':{'protocol_id':'89','vehicle_code':'0385'}})
    p['messages']=[{'protocol_id':'89','frequency':50,'package_order':1,'signals':[{'id':'s','type':'u8','byte_offset':0}]}]
    result=core.import_files([src],'data',p,tmp_path/'wrong.railview');assert result['errors']==1
    db=core.open_db(tmp_path/'wrong.railview');row=db.execute('select status,error,raw from packets').fetchone()
    assert row['status']=='协议未匹配' and '包序号 0' in row['error'] and zlib.decompress(row['raw'])==raw
    assert core.filters(errors_only=True)[0].find('协议未匹配')>=0
    db.close()

def test_header_raw_values_do_not_invent_frequency():
    p=core.default_protocol();p['format']='sz3';raw=make_frame('sz3')
    original,err=core.Decoder(p,'raw').decode(raw,['@length']);parsed,_=core.Decoder(p,'parsed').decode(raw,['@length'])
    assert not err and original['@length']['value']==48 and parsed['@length']['value']==67
    p['format']='sz6';values,err=core.Decoder(p,'raw').decode(make_frame('sz6'),['@frequency'])
    assert not values and '无频率编码' in err[0]


def test_thirty_two_signal_trends(tmp_path):
    import trends
    from test_core import packet
    source=tmp_path/'many.parquet';pq.write_table(pa.table({'data':[packet(bytes(range(32)))]}),source)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':str(i),'type':'u8','byte_offset':i} for i in range(32)]}]
    target=tmp_path/'many.railview';core.import_files([source],'data',p,target);db=core.open_db(target)
    data,stats=trends.collect(db,[str(i) for i in range(32)],'1=1',[])
    assert len(data)==32 and stats['numeric']==32
    db.close()



def test_analysis_integrated_search_and_commands(tmp_path, monkeypatch):
    import app

    monkeypatch.setattr(app, 'BASE', tmp_path)
    from test_core import packet
    p = core.default_protocol()
    p['messages'] = [dict(frequency=50, signals=[
        dict(id='signal0', name='Speed', type='u8', byte_offset=0),
        dict(id='signal1', name='Other', type='u8', byte_offset=1)])]
    raw = tmp_path/'raw.parquet'
    pq.write_table(pa.table({'data': [packet(b'123')]}), raw)
    analysis = tmp_path/'local.railview'
    core.import_files([raw], 'data', p, analysis)
    root = app.App()
    try:
        root.load_analysis(analysis)
        root.tabs.select(root.catalog_filters.master)
        root.update()
        keyword = root.catalog_filters.keyword_entry
        search_row = keyword.master
        assert any(widget.cget('text') == '搜索' for widget in search_row.winfo_children()
                   if isinstance(widget, app.ttk.Button))
        root.search.set('Speed')
        root.catalog_filters.minimum.set('1')
        keyword.focus_force()
        root.update()
        keyword.event_generate('<Return>')
        assert not root.catalog.get_children()
        root.catalog_filters.minimum.set('0')
        keyword.event_generate('<Return>')
        assert root.catalog.get_children() == ('signal0',)
        root.catalog.selection_set('signal0')
        root.catalog.focus_force()
        root.update()
        root.catalog.event_generate('<Return>')
        assert root.chosen == ['signal0']

        assert root.file_list_button.instate(['disabled'])
        root.file_info = [dict(path=str(raw), rows=1, size=raw.stat().st_size)]
        root.update_file_list_button()
        assert root.file_count.get() == '已选 1 个文件' and root.file_list_button.instate(['!disabled'])
        root.file_list_button.invoke()
        assert any(isinstance(w, app.tk.Toplevel) and w.title() == '待分析文件' for w in root.winfo_children())

        root.update_raw_export_menu()
        assert [root.raw_export_menu.entrycget(i,'label') for i in (0,1)] == [
            '当前选中报文（BIN）','当前筛选范围（ZIP）']
        assert root.raw_export_menu.entrycget(1,'state') == 'normal'
    finally:
        root.close_app()
