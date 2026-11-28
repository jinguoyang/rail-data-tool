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
        data=preview_data(25)
        query=dict(start='2026-11-16 00:00:00',end='2026-11-17 00:00:00',vehicles=['48'],types=[],packages=[])
        download.show_preview(data,query);root.update()
        result=download.match_view
        assert download.agent_toolbar.winfo_manager()
        assert isinstance(download.match_popup, tk.Toplevel)
        assert download.match_popup.grab_current()==download.match_popup
        root.state('zoomed');root.update()
        assert result.record_tree.winfo_height()>150
        assert not result.raw.winfo_manager()
        result.toggle_raw();root.update();assert result.raw.winfo_ismapped()
        result.toggle_raw()
        assert download.sample_button['text']=='试读与匹配'
        assert root.current_page=='数据下载' and download.tabs.select()==str(download.create_tab)
        assert len(result.record_tree.get_children())==20
        assert result.record_tree.set('0','vehicle')=='47'
        assert result.record_tree.set('0','time')==timestamp(TIME)
        import tkinter.font as tkfont
        body_font=tkfont.Font(root=result, font=ttk.Style(result).lookup('Treeview','font'))
        assert result.record_tree.column('time','width')>=body_font.measure(timestamp(TIME))+20
        assert result.record_tree.set('0','filter')=='车辆不符'
        assert result.record_tree.set('0','row')=='1'
        assert '车辆不符 25 行' in result.diagnosis.get()
        assert '48' in result.query_text.get()
        assert result.file_tree.set('0','rows')=='1000000'
        assert result.file_tree.set('0','compression')=='SNAPPY'
        assert result.column_tree.item(result.column_tree.get_children()[0],'values')[:4]==('data','BINARY','—','必填')
        assert result.group_tree.item(result.group_tree.get_children()[0],'values')[1]=='1000000'
        result.key_tree.selection_set('0');popup=result.view_key()
        text=next(w for w in descendants(popup) if isinstance(w,tk.Text))
        assert 'example' in text.get('1.0','end');popup.destroy()
        assert [result.tabs.tab(tab, 'text') for tab in result.tabs.tabs()]==['记录（前 20 行）','Parquet 元数据']
        assert [w['text'] for w in descendants(result) if isinstance(w,ttk.Button) and w['text'] not in ('显示原始报文','收起原始报文')]==['关闭']
        for tab in result.tabs.tabs():
            result.tabs.select(tab);root.update()
            assert result.tabs.winfo_height()>150
        result.tabs.select(1);root.update()
        for tab, tree in zip(result.metadata_tabs.tabs(), (result.column_tree, result.group_tree, result.key_tree)):
            result.metadata_tabs.select(tab);root.update()
            assert tree.winfo_height()>=60, (tree, tree.winfo_height())
        # Bad rows stay visible and do not receive invented header values.
        updated=preview_data(2);updated['records'][1]=dict(source=SOURCE,row=2,bytes=0,filter='INVALID',error='包头标记不匹配',dataPreview='')
        updated['badRows']=1
        download.show_preview(updated,query);root.update()
        assert download.match_view is result and len(download.tabs.tabs())==2
        result.record_tree.selection_set('1');result.select_record()
        assert '包头标记不匹配' in result.record_reason.get()
        assert result.record_tree.set('1','time')=='—'
        assert result.source.get()==SOURCE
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
        assert '自动升级' in result.metadata_note.get() and '旧版' in result.scope.get()
        assert not result.file_tree.get_children() and not result.column_tree.get_children()
        empty=dict(protocol='test',files=1,rows=0,badRows=0,matched=0,rowLimit=20,records=[],scan={},fileMetadata=[],issues=['文件损坏，无法读取元数据'])
        result.render(empty,{})
        assert not result.record_tree.get_children() and result.source.get()==''
        assert not hasattr(result, 'issue_tree')
        assert '文件损坏' in result.diagnosis.get()
        assert '2.1.22' not in result.metadata_note.get()
    finally:root.close_app()


def test_sample_action_renders_in_page_and_ignores_results_after_agent_change(tmp_path,monkeypatch):
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.download();win=root.pages['数据下载']
        win.line.set('line');win.rules={'line':dict(protocolSha256='hash')};win.paths=['a.parquet']
        calls=[]
        class Agent:
            def api(self,path,payload):
                calls.append((path,payload));return preview_data(12)
        win.client=lambda:Agent();win.run=lambda fn,done,*args:done(fn())
        win.query_action('sample');root.update()
        assert calls[0][0]=='/api/files/sample' and len(win.match_view.records)==12
        assert win.tabs.select()==str(win.create_tab) and win.match_popup.winfo_exists()
        assert win.match_view.query_text.get().startswith('本次条件')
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
        assert '未进行条件匹配' in win.match_view.diagnosis.get()
        popup=win.match_popup;popup.destroy();root.update()
        win.show_preview(data,{'format':'source'});root.update()
        assert win.match_popup is not popup and len(win.tabs.tabs())==2
    finally:root.close_app()
