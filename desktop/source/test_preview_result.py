import tkinter as tk
from tkinter import ttk
import app
from preview_result import PreviewResult, timestamp, amount

SOURCE='hdfs://nameservice1/user/bytedatabackup/suzhou5/2026-11-16/data-0-470.parquet'
TIME=1794813175648


def preview_data(count=20):
    records=[dict(source=SOURCE,row=i+1,bytes=30,vehicle='47',time=TIME+i,type=2,order=i%6,filter='VEHICLE',dataPreview='48454144',dataTruncated=False) for i in range(count)]
    return dict(protocol='苏州S1、贵阳2、苏州5共用包头',files=1,rows=count,badRows=0,matched=0,rowLimit=20,
        metadataLimit=3,truncated=True,scan=dict(earliest=TIME,latest=TIME+count-1,otherVehicle=count),
        records=records,issues=[],sampledFiles=[SOURCE],fileMetadata=[dict(source=SOURCE,bytes=2048,modified=TIME,rows=1000000,
        sampledRows=count,createdBy='parquet-mr 1.13.1',compression=['SNAPPY'],columns=[dict(name='data',physicalType='BINARY',logicalType='',repetition='REQUIRED',definitionLevel=0,repetitionLevel=0)],
        rowGroups=[dict(index=1,rows=1000000,bytes=20480,compressedBytes=2048)],keyValues={'writer.model.name':'example'})])


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def test_formatters_keep_millisecond_time_and_bytes():
    assert timestamp(0)=='1970-01-01 08:00:00.000'
    assert timestamp(TIME).endswith('.648')
    assert timestamp(None)=='—'
    assert timestamp('bad')=='时间无效'
    assert amount(0)=='0 B' and amount(2048)=='2.0 KiB'


def test_preview_table_formats_user_sample_and_metadata_and_caps_display(tmp_path,monkeypatch):
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.download();download=root.pages['数据下载']
        data=preview_data(25);data['_browseRoot']='/user/bytedatabackup'
        query=dict(start='2026-11-16 00:00:00',end='2026-11-17 00:00:00',vehicles=['48'],types=[],packages=[])
        download.show_preview(data,query);root.update()
        result=download.match_view
        assert download.agent_toolbar.winfo_manager()
        assert isinstance(download.match_popup, tk.Toplevel)
        assert download.match_popup.grab_current()==download.match_popup
        root.state('zoomed');root.update()
        assert result.tabs.select()==result.tabs.tabs()[0]
        result.tabs.select(result.records_tab);root.update()
        assert result.record_tree.winfo_height()>150
        assert not hasattr(result, 'raw_button') and not hasattr(result, 'source')
        assert download.sample_button['text']=='试读与匹配'
        assert root.current_page=='数据下载' and download.tabs.select()==str(download.create_tab)
        assert len(result.record_tree.get_children())==20
        assert result.record_tree.set('0','vehicle')=='47'
        assert result.record_tree.set('0','time')==timestamp(TIME)
        import tkinter.font as tkfont
        body_font=tkfont.Font(root=result, font=ttk.Style(result).lookup('Treeview','font'))
        assert result.record_tree.column('time','width')>=body_font.measure(timestamp(TIME))+20
        assert result.record_tree.set('0','filter')=='车辆不符'
        assert 'row' not in result.record_tree['columns'] and 'source' not in result.record_tree['columns']
        assert not hasattr(result, 'record_reason')
        assert '已试读' not in result.summary.get() and '匹配' not in result.summary.get()
        assert result.diagnosis.get().startswith('样本时间：')
        assert '48' in result.query_text.get()
        assert '不限' not in result.query_text.get() and '类型' not in result.query_text.get()
        result.render(data, {'vehicles':['48'],'packages':[0]});root.update()
        assert result.query_text.get()=='本次条件：车辆：48 · 包序号：0'
        result.render(data, {});root.update()
        assert not result.query_label.winfo_manager()
        result.render(data, query);root.update()
        assert result.query_label.winfo_manager()
        assert result.file_tree.set('0','source')=='suzhou5/2026-11-16/data-0-470.parquet'
        assert result.file_tree.set('0','rows')=='1000000'
        assert result.file_tree.set('0','compression')=='SNAPPY'
        assert not hasattr(result, 'metadata_tabs') and not hasattr(result, 'file_path')
        assert [result.tabs.tab(tab, 'text') for tab in result.tabs.tabs()]==['Parquet 元数据','data-0-470.parquet']
        assert [w['text'] for w in descendants(result) if isinstance(w,ttk.Button) and w['text'] not in ('显示原始报文','收起原始报文')]==['关闭']
        for tab in result.tabs.tabs():
            result.tabs.select(tab);root.update()
            assert result.tabs.winfo_height()>150
        result.tabs.select(1);root.update()
        # Bad rows stay visible and do not receive invented header values.
        updated=preview_data(2);updated['records'][1]=dict(source=SOURCE,row=2,bytes=0,filter='INVALID',error='包头标记不匹配',dataPreview='')
        updated['badRows']=1
        download.show_preview(updated,query);root.update()
        assert download.match_view is result and len(download.tabs.tabs())==2
        assert result.records[1]['error']=='包头标记不匹配'
        assert result.record_tree.set('1','time')=='—'
        root.show_page('主页');root.windows.download();root.update()
        assert download.match_view is result
        download.tabs.select(download.create_tab);root.update()
        assert download.agent_toolbar.winfo_ismapped() and download.connection_label.winfo_ismapped()
    finally:root.close_app()


def test_legacy_and_empty_preview_show_clear_metadata_and_reading_messages(tmp_path,monkeypatch):
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.download();download=root.pages['数据下载']
        legacy=preview_data(12);legacy.pop('fileMetadata');legacy.pop('rowLimit')
        download.show_preview(legacy,{})
        result=download.match_view;root.update()
        assert len(result.record_tree.get_children())==12
        assert '自动升级' in result.metadata_note.get() and not hasattr(result, 'scope')
        assert not result.file_tree.get_children()
        empty=dict(protocol='test',files=1,rows=0,badRows=0,matched=0,rowLimit=20,records=[],scan={},fileMetadata=[],issues=['文件损坏，无法读取元数据'])
        result.render(empty,{})
        assert not result.record_tree.get_children()
        assert not hasattr(result, 'issue_tree')
        assert result.diagnosis.get()==''
        assert '2.1.22' not in result.metadata_note.get()
    finally:root.close_app()


def test_sample_action_renders_in_page_and_ignores_results_after_agent_change(tmp_path,monkeypatch):
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.download();win=root.pages['数据下载']
        root.workspace.put('header','sample-header',{'name':'包头','version':'1','rule':{'minimumLength':1}})
        win.reload_headers();win.header_key.set('sample-header');win.config={'taskHeaderSelection':True};win.paths=['a.parquet']
        calls=[]
        class Agent:
            def api(self,path,payload=None,**kwargs):
                if path=='/api/files':return {'root':'/user/bytedatabackup'}
                calls.append((path,payload));return preview_data(12)
        win.client=lambda:Agent();win.run=lambda fn,done,*args:done(fn())
        win.query_action('sample');root.update()
        assert calls[0][0]=='/api/files/sample' and len(win.match_view.records)==12
        assert win.tabs.select()==str(win.create_tab) and win.match_popup.winfo_exists()
        assert win.match_view.query_text.get()==''
        original=win.match_view.data
        def switched(fn,done,*args):
            data=fn();win.site=lambda:'another-site';done(data)
        win.run=switched;win.query_action('sample')
        assert win.match_view.data is original
    finally:root.close_app()


def test_source_preview_has_no_filter_result_and_recreates_closed_popup(tmp_path, monkeypatch):
    root=app.App()
    try:
        root.windows.download();win=root.pages['数据下载']
        data=preview_data(20)
        for record in data['records']: record['filter']='UNFILTERED'
        win.show_preview(data,{'format':'source','vehicles':['48']});root.update()
        assert win.match_view.record_tree.set('0','filter')=='未筛选'
        assert '48' not in win.match_view.query_text.get()
        assert '匹配' not in win.match_view.diagnosis.get()
        popup=win.match_popup;popup.destroy();root.update()
        win.show_preview(data,{'format':'source'});root.update()
        assert win.match_popup is not popup and len(win.tabs.tabs())==2
    finally:root.close_app()


def test_selected_file_requests_its_own_twenty_rows_and_ignores_stale_response():
    root=tk.Tk()
    try:
        pending=[]
        view=PreviewResult(root,root.destroy,lambda source,query,done:pending.append((source,query,done)))
        data=preview_data();data['fileMetadata'].append(dict(source=SOURCE+'second',rows=100,sampledRows=0))
        view.render(data,{'vehicles':['48']});root.update()
        assert view.tabs.select()==view.tabs.tabs()[0]
        view.file_tree.selection_set('0');root.update()
        view.file_tree.selection_set('1');root.update()
        assert pending[-1][0]==SOURCE+'second' and pending[-1][1]['vehicles']==['48']
        pending[-1][2](preview_data(20));root.update()
        assert len(view.records)==20 and view.tabs.select()==str(view.records_tab)
        assert view.tabs.tab(view.records_tab,'text')=='data-0-470.parquetsecond'
        view.file_tree.selection_set('0');root.update()
        pending[-2][2](preview_data(1));root.update()
        assert not view.records
        pending[-1][2](preview_data(12));root.update()
        assert len(view.records)==12
    finally:root.destroy()

def test_selected_preview_file_uses_single_relative_path_and_keeps_conditions(monkeypatch):
    import desktop_windows as ui
    from types import SimpleNamespace
    import queue
    calls=[];results=[]
    class Agent:
        def api(self,path,data=None,**kwargs):
            calls.append((path,data,kwargs))
            return {'root':'/user/bytedatabackup'} if path=='/api/files' else preview_data()
    class Thread:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(ui.threading,'Thread',Thread)
    win=SimpleNamespace(client=lambda:Agent(),site=lambda:'site',jobs=queue.Queue())
    query={'line':'suzhou5','format':'raw','vehicles':['48'],'paths':['old'],'scanStart':'old','scanEnd':'old'}
    ui.DownloadWindow.sample_preview_file(win,SOURCE,query,lambda *args:results.append(args))
    callback,data=win.jobs.get_nowait();callback(data)
    sent=calls[-1][1]
    assert sent['hdfsPaths']==['suzhou5/2026-11-16/data-0-470.parquet']
    assert sent['vehicles']==['48'] and not any(key in sent for key in ('paths','scanStart','scanEnd'))
    assert query['paths']==['old'] and results
    ui.DownloadWindow.sample_preview_file(win,'hdfs://other/outside.parquet',query,lambda *args:results.append(args))
    callback,data=win.jobs.get_nowait();callback(data)
    assert results[-1][0] is None and '根目录' in str(results[-1][1])
