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
    header={'name':'测试包头','version':'1','rule':{'minimumLength':1}}
    root.workspace.put('header','test-header',header)
    win.reload_headers();win.header_key.set('test-header')
    win.header_name.set(next(iter(win.header_keys)))
    win.config = dict(directSourceDownload=True, taskHeaderSelection=True, version='2.1.25', optionalTimeFilters=True)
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
        assert q == dict(format='source', start='', end='', vehicles=[], types=[], packages=[], hdfsPaths=win.paths)
        win.config.pop('taskHeaderSelection')
        with pytest.raises(ValueError, match='Agent 自动升级'): win.query()
        win.config['taskHeaderSelection'] = True
        win.format_buttons['parquet'].invoke(); root.update()
        assert win.start.get()=='2026-11-28 00:00:00' and win.advanced['types'].get()=='invalid'
        assert win.sample_button.instate(['!disabled'])
        assert all(not w.instate(['disabled']) for w in win.filter_widgets)
        assert win.filter_widgets[0].entry.instate(['readonly'])
        win.advanced['types'].set('50, 100'); win.advanced['packages'].set('1')
        q = win.query()
        assert q['types']==[50,100] and q['packages']==[1] and q['vehicles']==['1','2']
        assert q['start']=='2026-11-28 00:00:00' and q['header']['id']=='test-header'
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
        count=len(calls);win.config.pop('taskHeaderSelection');win.query_action('submit')
        assert len(calls)==count and 'Agent 自动升级' in win.status.get()
        win.reuse(dict(line='line',format='source',start=None,end=None,hdfsPaths=['line/a.parquet']))
        assert win.start.get()==win.end.get()=='' and win.paths==['line/a.parquet']
        assert win.sample_button.instate(['disabled'])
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
            win.path_count.set('已选 100 个路径 · 10000 个文件 · 999.9 TiB')
            root.update()
            summary = win.path_count_label
            assert int(summary.cget('wraplength')) == 0
            assert summary.winfo_width() >= summary.winfo_reqwidth()
            assert summary.winfo_rooty() < win.add_paths_button.winfo_rooty() + win.add_paths_button.winfo_height()

            for widget in descendants(win.create_tab):
                if widget.winfo_ismapped() and isinstance(widget,(ttk.Button,ttk.Entry,ttk.Combobox,ttk.Radiobutton)):
                    assert widget.winfo_height()>=widget.winfo_reqheight(), (dimensions,str(widget),widget.winfo_height(),widget.winfo_reqheight())
                    assert widget.winfo_rooty()+widget.winfo_height()<=win.create_tab.winfo_rooty()+win.create_tab.winfo_height(), (dimensions,str(widget))
                    assert widget.winfo_rootx()+widget.winfo_width()<=win.create_tab.winfo_rootx()+win.create_tab.winfo_width(), (dimensions,str(widget))
        assert len(set(right_widths))==1, right_widths
        labels=[widget for widget in descendants(win.create_tab) if isinstance(widget,ttk.Label)]
        for var in (win.conditions_hint,):
            label=next(widget for widget in labels if str(widget.cget('textvariable'))==str(var))
            assert int(label.cget('wraplength'))==0
        assert not any(isinstance(widget,ttk.Button) and widget['text']=='查看协议差异 / 下发' for widget in descendants(win.create_tab))
        assert not hasattr(win, 'format_hint')
        assert win.header_box.winfo_width() > win.filter_widgets[-1].winfo_width()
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
        assert calls[-1][1]=={'hdfsPaths':['second.parquet']}
        win.clear_paths();win.after_cancel(win.estimate_timer);win.start_estimate()
        assert win.path_count.get()=='尚未选择路径'
        labels=[w for w in descendants(win) if isinstance(w,ttk.Label)]
        assert not any('目录会递归' in str(w['text']) for w in labels)
        assert win.path_count_label.winfo_rootx()>=win.add_paths_button.winfo_rootx()+win.add_paths_button.winfo_width()
        assert not hasattr(win,'preview_button')
    finally:root.close_app()


def test_header_selection_is_optional_only_for_original_download_and_buttons_share_footer(tmp_path,monkeypatch):
    root,win=open_download(tmp_path,monkeypatch)
    try:
        win.header_key.set('');win.update_query_actions()
        assert win.sample_button.instate(['disabled'])
        with pytest.raises(ValueError,match='协议包头'):win.query()
        win.format.set(ui.FORMATS['source'])
        assert 'header' not in win.query() and 'line' not in win.query()
        with pytest.raises(ValueError,match='协议包头'):win.query(for_sample=True)
        win.header_key.set('test-header');win.update_query_actions()
        assert win.sample_button.instate(['!disabled'])
        assert win.query(for_sample=True)['header']['name']=='测试包头'
        assert win.sample_button.master==win.submit_button.master
        assert win.sample_button.pack_info()['side']=='left'
        assert win.submit_button.pack_info()['side']=='right'
        assert not hasattr(win,'line_box')
        assert win.header_box.master.master.cget('text')=='输出格式'
    finally:root.close_app()



def test_filtered_download_submits_open_time_range_without_confirmation(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        calls = []

        class Agent:
            def api(self, path, payload):
                calls.append((path, payload))
                return {'id': 'created'}

        win.client = lambda: Agent()
        win.run = lambda request, *_args, **_kwargs: request()
        monkeypatch.setattr(ui.messagebox, 'askyesno', lambda *args, **kwargs: pytest.fail('unexpected confirmation'))
        win.start.set('2026-11-28 08:00:00')
        win.query_action('submit')
        assert calls[-1][0] == '/api/tasks'
        assert calls[-1][1]['start'] == win.start.get() and not calls[-1][1]['end']
        win.config.pop('optionalTimeFilters')
        win.query_action('submit')
        assert len(calls) == 1 and '2.1.25' in win.status.get()
    finally:
        root.close_app()


def test_zip_click_during_history_refresh_opens_dialog_and_downloads(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        key = '4fe8df8b-9e75-4a66-81fd-36d0782d12e2'
        record = dict(id=key, created='now', state='SUCCEEDED', sha256='a'*64,
                      query={'format':'raw', 'line':'test-header'})
        calls, jobs = [], []

        class Agent:
            def api(self, path, **kwargs):
                calls.append(path)
                assert path == '/api/tasks'
                return dict(items=[record], page=1, pages=1, total=1)

            def download(self, task, target, progress, stop):
                calls.append((task, target))
                return target

        agent = Agent()
        win.client = lambda: agent
        win.history_tree.insert('', 'end', iid=key)
        win.history_tree.selection_set(key)

        def run(request, done, *_args, **_kwargs):
            jobs.append(lambda: done(request()))

        def save(**kwargs):
            assert kwargs['initialdir'] == str(tmp_path)
            calls.append(kwargs['initialfile'])
            return str(tmp_path/'saved.zip')

        win.run = run
        monkeypatch.setattr(ui.filedialog, 'asksaveasfilename', save)
        win.refresh_history()
        win.task_action('download')
        assert not calls and '完成后打开' in win.status.get()
        jobs.pop(0)()
        assert calls == ['/api/tasks', f'raw-bin-test-header-{key}.zip']
        jobs.pop(0)()
        assert calls[-1] == (key, str(tmp_path/'saved.zip'))
        assert '已下载并校验' in win.status.get()
    finally:
        root.close_app()



def test_history_columns_scroll_to_full_description(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tkinter import font

    root, win = open_download(tmp_path,monkeypatch)
    try:
        message = '结果已超过保留天数，可使用原条件重新提交任务。' * 6
        item = dict(id='history-item',created='2026-11-29T16:19:42.112938Z',state='EXPIRED',
                    query=dict(format='source'),message=message)
        response = dict(page=1,pages=1,total=1,items=[item])
        monkeypatch.setattr(win,'client',lambda:SimpleNamespace(api=lambda *args,**kw:response))
        monkeypatch.setattr(win,'run',lambda work,done,*args,**kw:done(work()))
        win.tabs.select(win.history_tab)
        win.refresh_history(1)
        root.update()
        tree = win.history_tree
        text_font = font.Font(root=tree,font=ttk.Style(tree).lookup('Treeview','font'))
        assert tree.set(item['id'],'message') == message
        assert tree.column('message','width') >= text_font.measure(message)+16
        bar = next(w for w in tree.master.winfo_children()
                   if isinstance(w,ttk.Scrollbar) and str(w['orient'])=='horizontal')
        assert bar.winfo_viewable() and tree.xview()[1] < 1
        tree.tk.call(bar['command'],'moveto',1)
        root.update_idletasks()
        assert tree.xview()[0] > 0 and tree.xview()[1] == 1
        x,_,width,_ = tree.bbox(item['id'],'message')
        assert 0 <= tree.winfo_width()-(x+width) <= 4
    finally:
        root.close_app()


def test_history_buttons_follow_selected_task_and_local_download(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        win.tabs.select(win.history_tab)
        root.update()
        download = win.download_button
        remote = win.remote_task_button
        navigation = win.reuse_button.master.pack_slaves()
        assert navigation[0].cget('text') == '查询 / 刷新'
        assert navigation[1] == win.reuse_button
        assert [widget.cget('text') for widget in navigation[2:4]] == ['上一页', '下一页']
        assert download in navigation
        assert download.winfo_rooty() == navigation[3].winfo_rooty()
        assert win.history_tree.bind('<Double-1>')
        assert not remote.winfo_ismapped() and download.instate(['disabled'])
        assert download.winfo_rootx() + download.winfo_width() == download.master.winfo_rootx() + download.master.winfo_width()

        key = 'test-history-task'
        item = dict(id=key, state='RUNNING', query={'format': 'raw', 'line': 'test-header'})
        win.history_tasks[key] = item
        win.history_tree.insert('', 'end', iid=key)
        win.history_tree.selection_set(key)
        root.update()
        assert remote.winfo_ismapped() and remote.cget('text') == '取消任务'
        assert remote.instate(['!disabled']) and download.instate(['disabled'])
        item['cancelRequested'] = True
        win.update_history_actions()
        assert remote.instate(['disabled'])

        item.update(state='SUCCEEDED', sha256='a'*64)
        win.update_history_actions()
        assert not remote.winfo_manager()
        assert win.history_context.entrycget('删除任务和结果','state') == 'normal'
        assert download.cget('text') == '下载文件' and download.instate(['!disabled'])

        jobs = []
        class Agent:
            def download(self, task, target, progress, stop):
                assert task == key and stop.is_set()
                raise InterruptedError('已取消下载')

        agent = Agent()
        win.client = lambda: agent
        win.run = lambda request, done, text, on_error: jobs.append((request, on_error))
        monkeypatch.setattr(ui.filedialog, 'asksaveasfilename', lambda **kwargs: str(tmp_path/'saved.zip'))
        download.invoke()
        assert download.cget('text') == '取消下载'
        win.history_tree.selection_remove(key)
        root.update()
        assert download.instate(['!disabled'])
        download.invoke()
        assert download.instate(['disabled']) and win.stop.is_set()
        request, failed = jobs.pop()
        with pytest.raises(InterruptedError) as error:
            request()
        failed(error.value)
        assert download.cget('text') == '下载文件'
        assert '已取消下载' in win.status.get()

        item['state'] = 'FAILED'
        win.history_tree.selection_set(key)
        root.update()
        assert not remote.winfo_manager() and download.instate(['disabled'])
        assert win.history_context.entrycget('删除任务和结果','state') == 'normal'
    finally:
        root.close_app()


def test_linked_download_round_trip_and_sample_without_root_listing(tmp_path, monkeypatch):
    from workspace import inspect_inputs
    from types import SimpleNamespace
    import threading
    import json
    import zipfile
    import pyarrow as pa
    import pyarrow.parquet as pq
    root, win = open_download(tmp_path, monkeypatch)
    try:
        key = 'a' * 32
        protocol = app.core.default_protocol()
        index = dict(header='test-header', line='test', name='线路协议', version='1')
        root.workspace.put('protocol_index', key, index)
        root.workspace.put('protocol', key, dict(index, protocol=protocol))
        win.analysis_choices()
        win.analysis_menu.invoke(1)
        win.format.set(ui.FORMATS['parquet'])
        query = win.query()
        assert query['analysisProtocolSha256'] == app.core.protocol_digest(protocol)
        query['line'] = query['header']['id']
        archive = tmp_path / 'returned.zip'
        source = tmp_path / 'data.parquet'
        pq.write_table(pa.table({'data':[b'x']}), source)
        with zipfile.ZipFile(archive, 'w') as out:
            out.writestr('manifest.json', json.dumps(dict(query=query)))
            out.write(source, source.name)
        files = inspect_inputs([archive], threading.Event(), root.workspace.data)
        archive.unlink()
        assert root.windows.archive_protocol(files) == key
        win.reuse(query)
        assert win.query()['analysisProtocolSha256'] == query['analysisProtocolSha256']
        root.workspace.put('protocol', key, dict(index, protocol=dict(protocol, version='changed')))
        assert root.windows.archive_protocol(files) is None

        results = []
        def api(path, payload):
            assert path == '/api/files/sample'
            return {'records': [{'source':'hdfs://h/path'}]}
        win.client = lambda: SimpleNamespace(api=api)
        win.run = lambda request, done, *_: done(request())
        win.show_preview = lambda data, query: results.append(data)
        win.query_action('sample')
        assert results[0]['records'][0]['source'] == 'hdfs://h/path'
    finally:
        root.close_app()


def test_task_details_formats_legacy_filters_and_original_download():
    task = dict(id='task-1', state='NO_MATCH', created='2026-11-29T03:15:00Z',
                query=dict(format='parquet', scanStart='2026-11-28', scanEnd='2026-11-29',
                           vehicles=['01', '02'], types=[0]), completedFiles=2, files=2,
                rows=1234, matched=0, details=dict(reason='车辆不符', scan=dict(otherVehicle=1234)))
    rendered = ui.format_task_details(task)
    assert '2026-11-29 11:15:00' in rendered
    assert '命中记录 Parquet' in rendered and '无命中' in rendered
    assert '2026-11-28 至 2026-11-29' in rendered and '01、02' in rendered
    assert '报文类型　0' in rendered and '命中行数　0' in rendered
    assert '车辆不符　1,234' in rendered

    task['query'] = dict(format='source', hdfsPaths=['line/input.parquet'])
    rendered = ui.format_task_details(task)
    assert 'line/input.parquet' in rendered and '文件进度　2 / 2' in rendered
    assert '命中行数' not in rendered


def test_header_auto_link_and_download_handoff(tmp_path, monkeypatch):
    root, win = open_download(tmp_path, monkeypatch)
    try:
        protocol = app.core.default_protocol()
        protocol['version'] = '历史版本'
        index = dict(header='test-header', line='test', name='线路协议', version=protocol['version'])
        root.workspace.put('protocol_index', 'only', index)
        root.workspace.put('protocol', 'only', dict(index, protocol=protocol))
        win.choose_header()
        assert win.analysis_key == 'only' and '历史版本' in win.analysis_suggestion.get()
        root.workspace.put('protocol_index', 'other', dict(index, version='新版'))
        root.workspace.put('download_analysis', f'{win.site()}:test-header', {'key':'only'})
        win.choose_header()
        assert win.analysis_key is None and '上次确认版本：历史版本' in win.analysis_suggestion.get()

        key = 'fixture-download'
        win.history_tasks[key] = dict(id=key, state='SUCCEEDED', sha256='a'*64, query={'format':'source'})
        win.history_tree.insert('', 'end', iid=key)
        win.history_tree.insert('', 'end', iid='other-result')
        win.history_tree.selection_set(key)
        saved = tmp_path/'fixture.zip'
        saved.write_bytes(b'fixture')
        class Agent:
            def download(self, *_args):
                return saved
        monkeypatch.setattr(ui.filedialog, 'asksaveasfilename', lambda **kwargs: str(saved))
        win.run = lambda request, done, *_args, **_kwargs: done(request())
        paths = []
        monkeypatch.setattr(root, 'add_analysis_files', paths.extend)
        win.save_task_zip(Agent(), key)
        assert win.add_download_button.winfo_manager() == 'pack'
        win.history_tree.selection_set('other-result')
        win.update_history_actions()
        assert not win.add_download_button.winfo_manager()
        win.add_download_to_analysis()
        assert not paths
        win.history_tree.selection_set(key)
        win.update_history_actions()
        win.add_download_button.invoke()
        assert paths == [str(saved)] and root.current_page == '数据分析'
    finally:
        root.close_app()
