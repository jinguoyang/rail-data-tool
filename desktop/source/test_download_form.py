from tkinter import ttk
import pytest
import app
import desktop_windows as ui
from datetime_picker import DateTimePicker


def open_download(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'BASE', tmp_path)
    root = app.App()
    root.windows.download()
    win = root.windows.open_windows['数据下载']
    win.line.set('line'); win.line_name.set('测试线路')
    win.rules = {'line': dict(name='测试线路', protocolSha256='hash')}
    win.line_keys = {'测试线路': 'line'}
    win.config = dict(directSourceDownload=True, version='2.1.21')
    win.paths = ['line/2026-11-28/data.parquet']
    win.render_paths()
    root.update()
    return root, win


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def test_source_mode_disables_filters_ignores_stale_values_and_restores_draft(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        win.start.set('2026-11-28 00:00:00'); win.end.set('2026-11-29 00:00:00')
        win.advanced['vehicles'].set('1, 2'); win.advanced['types'].set('invalid'); win.advanced['packages'].set('bad')
        win.format_buttons['source'].invoke(); root.update()
        for widget in win.filter_widgets:
            if isinstance(widget, DateTimePicker):
                assert widget.entry.instate(['disabled']) and widget.button.instate(['disabled'])
            else:
                assert widget.instate(['disabled'])
        assert win.sample_button.instate(['!disabled'])
        q = win.query()
        assert q == dict(line='line', format='source', start='', end='', vehicles=[], types=[], packages=[], hdfsPaths=win.paths)
        win.config.pop('directSourceDownload')
        with pytest.raises(ValueError, match='升级 Agent'): win.query()
        win.config['directSourceDownload'] = True
        win.format_buttons['parquet'].invoke(); root.update()
        assert win.start.get()=='2026-11-28 00:00:00' and win.advanced['types'].get()=='invalid'
        assert win.sample_button.instate(['!disabled'])
        assert all(not w.instate(['disabled']) for w in win.filter_widgets)
        assert win.filter_widgets[0].entry.instate(['readonly'])
        win.advanced['types'].set('50, 100'); win.advanced['packages'].set('1')
        q = win.query()
        assert q['types']==[50,100] and q['packages']==[1] and q['vehicles']==['1','2']
        assert q['start']=='2026-11-28 00:00:00' and q['expectedProtocol']=='hash'
        win.format_buttons['raw'].invoke()
        assert win.query()['format']=='raw'
        assert ui.FORMATS['source']=='原始 Parquet'
        assert len(win.format_buttons)==3
    finally:
        win.close(); root.destroy()


def test_source_submit_payload_preview_reuse_and_old_agent_guard(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        calls=[]; notes=[]
        class FakeAgent:
            def api(self,path,payload=None,**kwargs):
                calls.append((path,payload))
                return dict(files=1,bytes=1024,id='created',page=1,pages=1,total=0,items=[],root='/user/bytedatabackup')
        win.client=lambda:FakeAgent()
        win.run=lambda fn,done,*args,**kwargs:done(fn())
        monkeypatch.setattr(ui.messagebox,'askyesno',lambda title,note,**kwargs:notes.append(note) or True)
        win.format.set(ui.FORMATS['source'])
        win.start.set('invalid'); win.advanced['types'].set('not a number')
        win.query_action('sample'); assert any(path=='/api/files/sample' and payload['format']=='source' for path,payload in calls)
        win.query_action('preview'); assert calls[-1][0]=='/api/files/preview'
        win.query_action('submit')
        submitted=next(payload for path,payload in calls if path=='/api/tasks' and payload)
        assert submitted['start']==submitted['end']=='' and submitted['types']==[]
        assert 'expectedProtocol' not in submitted and '不按报文时间' in notes[0]
        count=len(calls);win.config.pop('directSourceDownload');win.query_action('submit')
        assert len(calls)==count and '升级 Agent' in win.status.get()
        win.reuse(dict(line='line',format='source',start=None,end=None,hdfsPaths=['line/a.parquet']))
        assert win.start.get()==win.end.get()=='' and win.paths==['line/a.parquet']
        assert win.sample_button.instate(['!disabled'])
    finally:
        win.close(); root.destroy()


def test_download_columns_scrollbars_and_actions_fit_default_and_minimum_size(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        win.paths=[f'line/2026-11-28/very-long-path-part/{i:03}/data.parquet' for i in range(100)]
        win.render_paths()
        right_widths=[]
        for dimensions in ('1130x690','1080x660','1400x900','zoomed'):
            if dimensions=='zoomed':
                root.state('zoomed')
            else:
                root.state('normal');root.geometry(dimensions)
            root.update()
            assert win.paths_panel.winfo_rootx()+win.paths_panel.winfo_width()<=win.options_panel.winfo_rootx()
            right_widths.append(win.options_panel.winfo_width())
            if root.winfo_width()>=1300:
                assert win.paths_panel.winfo_width()>win.options_panel.winfo_width()
            inputs=[widget.entry if isinstance(widget,DateTimePicker) else widget for widget in win.filter_widgets]
            positions={(widget.winfo_rootx(),widget.winfo_width()) for widget in inputs}
            assert len(positions)==1, (dimensions,positions)
            assert all(button.winfo_ismapped() for button in win.format_buttons.values())
            assert win.path_vertical.winfo_ismapped() and win.path_horizontal.winfo_ismapped()
            for widget in descendants(win.create_tab):
                if widget.winfo_ismapped() and isinstance(widget,(ttk.Button,ttk.Entry,ttk.Combobox,ttk.Radiobutton)):
                    assert widget.winfo_height()>=widget.winfo_reqheight(), (dimensions,str(widget),widget.winfo_height(),widget.winfo_reqheight())
                    assert widget.winfo_rooty()+widget.winfo_height()<=win.create_tab.winfo_rooty()+win.create_tab.winfo_height(), (dimensions,str(widget))
                    assert widget.winfo_rootx()+widget.winfo_width()<=win.create_tab.winfo_rootx()+win.create_tab.winfo_width(), (dimensions,str(widget))
        assert len(set(right_widths))==1, right_widths
        # A two-line rule message becoming one line must not move either column.
        long_rule='待配置桌面下载规则 · Agent规则 苏州S1、贵阳2、苏州5共用包头 / 7e9fdebb3e'
        def geometry():
            return tuple((widget.winfo_rooty(), widget.winfo_height()) for widget in
                         (win.paths_panel, win.options_panel, win.conditions_panel, win.create_actions))
        win.format.set(ui.FORMATS['parquet']);win.sync_status.set(long_rule);root.update()
        baseline=geometry()
        for output in ('source','raw','parquet','source','parquet'):
            win.format.set(ui.FORMATS[output])
            if output!='source':win.sync_status.set(long_rule)
            root.update()
            assert geometry()==baseline, (output,baseline,geometry())
        labels=[widget for widget in descendants(win.create_tab) if isinstance(widget,ttk.Label)]
        for var in (win.format_hint,win.conditions_hint):
            label=next(widget for widget in labels if str(widget.cget('textvariable'))==str(var))
            assert int(label.cget('wraplength'))==0
        assert not any(isinstance(widget,ttk.Button) and widget['text']=='查看协议差异 / 下发' for widget in descendants(win.create_tab))
        assert '100' in win.path_count.get()
        win.path_list.yview_moveto(1); root.update(); assert win.path_list.yview()[0]>0
        win.path_list.selection_set(99);win.remove_paths();assert len(win.paths)==99
        assert all(not isinstance(w,ttk.LabelFrame) or w['text']!='高级筛选' for w in descendants(win))
        assert all(w.master==win.conditions_panel for w in win.filter_widgets if isinstance(w,DateTimePicker))
    finally:
        win.close(); root.destroy()


def test_scope_selection_controls_estimate_and_sample_in_every_format(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        for label in ui.FORMATS.values():
            win.format.set(label)
            win.clear_paths()
            assert win.sample_button.instate(['disabled'])
            win.paths=['a.parquet']; win.render_paths()
            assert win.sample_button.instate(['!disabled'])
            win.path_list.selection_set(0); win.remove_paths()
            assert win.sample_button.instate(['disabled'])
    finally:
        root.close_app()


def test_auto_estimate_updates_header_and_discards_old_scope(tmp_path,monkeypatch):
    root,win=open_download(tmp_path,monkeypatch)
    try:
        calls=[];workers=[]
        class Agent:
            def api(self,path,payload):calls.append((path,payload));return {'files':3,'bytes':2097152}
        class Thread:
            def __init__(self,target,**kwargs):self.target=target
            def start(self):workers.append(self.target)
        monkeypatch.setattr(ui.threading,'Thread',Thread)
        win.connected='site';win.site=lambda:'site';win.windows.client=lambda key:Agent()
        win.schedule_estimate();win.after_cancel(win.estimate_timer);win.start_estimate()
        win.paths=['second.parquet'];win.render_paths()
        workers.pop(0)();callback,data=win.jobs.get_nowait();callback(data)
        assert '3 个文件' not in win.path_count.get()
        workers.pop(0)();callback,data=win.jobs.get_nowait();callback(data)
        assert '已选 1 个路径 · 3 个文件 · 2.0 MiB'==win.path_count.get()
        assert calls[-1][1]=={'line':'line','hdfsPaths':['second.parquet']}
        win.clear_paths();win.after_cancel(win.estimate_timer);win.start_estimate()
        assert win.path_count.get()=='尚未选择路径'
        labels=[w for w in descendants(win) if isinstance(w,ttk.Label)]
        assert not any('目录会递归' in str(w['text']) for w in labels)
        assert win.path_count_label.winfo_rootx()>=win.add_paths_button.winfo_rootx()+win.add_paths_button.winfo_width()
        assert not hasattr(win,'preview_button')
    finally:root.close_app()
