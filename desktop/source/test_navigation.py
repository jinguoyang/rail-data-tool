import json
import threading
import time
import tkinter as tk
from tkinter import ttk
import app
import core
from desktop_windows import Page, Window, FORMATS
from test_header_form import PRESETS
from test_core import packet


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def settle(root, predicate):
    deadline=time.monotonic()+10
    while not predicate() and time.monotonic()<deadline:
        root.update()
        time.sleep(.01)
    root.update()
    assert predicate()


def test_single_window_navigation_preserves_download_analysis_and_header_draft(tmp_path, monkeypatch):
    import pyarrow as pa
    import pyarrow.parquet as pq
    (tmp_path/'header-presets.json').write_text(json.dumps(PRESETS),'utf8')
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    errors=[]
    root.report_callback_exception=lambda *error:errors.append(error)
    try:
        root.update()
        assert root.current_page=='主页' and root.home_button.instate(['disabled'])
        assert not root.analysis_panel.winfo_ismapped()
        assert not any(isinstance(w,ttk.Label) and w.cget('text')=='车辆原始数据工具' for w in descendants(root))
        root.home_actions['数据下载'].invoke();root.update()
        download=root.pages['数据下载']
        assert isinstance(download,Page) and not isinstance(download,tk.Toplevel)
        assert download.winfo_toplevel() is root and root.current_page=='数据下载'
        download.paths=['line/day/a.parquet'];download.render_paths()
        download.start.set('2026-11-28 00:00:00');download.advanced['vehicles'].set('CAR01')
        download.format.set(FORMATS['source'])
        root.home_button.invoke();root.update()
        assert root.current_page=='主页' and not download.winfo_ismapped() and not download.stop.is_set()
        root.home_actions['数据分析'].invoke();root.update()
        assert root.current_page=='数据分析' and root.analysis_panel.winfo_ismapped()
        root.home_button.invoke();root.home_actions['数据下载'].invoke();root.update()
        assert root.pages['数据下载'] is download and download.paths==['line/day/a.parquet']
        assert download.start.get()=='2026-11-28 00:00:00' and download.advanced['vehicles'].get()=='CAR01'
        assert download.sample_button.instate(['disabled'])
        root.windows.protocols();editor=root.pages['协议编辑器'];settle(root,lambda:not editor.running)
        assert editor.winfo_toplevel() is root and not download.winfo_ismapped()
        notebook=next(w for w in editor.winfo_children() if isinstance(w,ttk.Notebook))
        headers=editor.nametowidget(notebook.tabs()[1]);notebook.select(headers);root.update()
        next(w for w in descendants(headers) if isinstance(w,ttk.Button) and w.cget('text')=='+').invoke()
        name=next(w for w in descendants(headers) if isinstance(w,ttk.Entry))
        name.delete(0,'end');name.insert(0,'未保存草稿')
        root.home_button.invoke();root.home_actions['协议编辑器'].invoke();root.update()
        assert root.pages['协议编辑器'] is editor and name.get()=='未保存草稿'
        assert notebook.select()==str(headers)
        # Dialogs launched from an embedded page belong to the root toplevel.
        import protocol_editor
        child=protocol_editor.Editor(editor,core.default_protocol(),None)
        root.update();assert str(child.transient())==str(root);child.destroy()
        auxiliary=Window(download,'辅助测试','900x600');root.update()
        assert str(auxiliary.transient())==str(root);auxiliary.close()
        assert not any(isinstance(w,tk.Toplevel) for w in descendants(root))
        # Opening an existing analysis returns to the analysis page automatically.
        raw=tmp_path/'raw.parquet';pq.write_table(pa.table({'data':[packet(b'\x01')]}),raw)
        target=tmp_path/'test.railview';core.import_files([raw],'data',core.default_protocol(),target)
        root.show_page('主页');root.load_analysis(target);root.update()
        database=root.db;root.train.set('draft-filter');root.show_packet(1)
        root.show_page('主页');root.windows.download();root.show_page('数据分析');root.update()
        assert root.db is database and root.train.get()=='draft-filter' and root.current_id==1
        assert not any(isinstance(w,tk.Toplevel) for w in descendants(root))
        assert not errors, errors
        timers={root.poll_id,download.poll_id,download.history_timer,editor.poll_id}
        root.close_app()
        assert not timers.intersection(root.tk.call('after','info'))
    finally:
        try:exists=root.winfo_exists()
        except tk.TclError:exists=False
        if exists:root.close_app()


def test_hidden_page_keeps_worker_but_pauses_history_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App();gate=threading.Event();started=threading.Event()
    try:
        root.windows.download();download=root.pages['数据下载'];root.update()
        def work():
            started.set();gate.wait(5);return 'completed'
        results=[]
        download.run(work,results.append)
        assert started.wait(2)
        root.show_page('主页');root.update()
        assert download.running and not download.stop.is_set()
        gate.set();settle(root,lambda:results==['completed'])
        assert root.current_page=='主页' and not download.running
        calls=[];download.refresh_history=lambda:calls.append('refresh')
        download.connected='fixture';download.tabs.select(download.history_tab);root.update()
        calls.clear()
        download.after_cancel(download.history_timer);download.auto_refresh()
        assert calls==[]
        root.windows.download();root.update();calls.clear()
        download.after_cancel(download.history_timer);download.auto_refresh()
        assert calls==['refresh']
        download.close();root.windows.download();root.update()
        assert root.pages['数据下载'] is not download and root.pages['数据下载'].winfo_ismapped()
    finally:
        gate.set();root.close_app()



def test_analysis_selects_bundled_protocols_and_preserves_open_snapshot(tmp_path, monkeypatch):
    import copy
    import pyarrow as pa
    import pyarrow.parquet as pq
    from test_presets import protocol

    library = tmp_path/'protocols'
    library.mkdir()
    draft = protocol()
    draft['name'] = '测试解析协议'
    for frequency in (100, 200):
        message = copy.deepcopy(draft['messages'][0])
        message['frequency'] = frequency
        for signal in message['signals']:
            signal['id'] += f'-{frequency}'
        draft['messages'].append(message)
    (library/'protocol.json').write_text(json.dumps(draft), encoding='utf-8')
    monkeypatch.setattr(app, 'BASE', tmp_path)
    raw = tmp_path/'raw.parquet'
    pq.write_table(pa.table({'data': [packet(b'raw')]}), raw)
    saved = tmp_path/'existing.railview'
    core.import_files([raw], 'data', core.default_protocol(), saved)

    root = app.App()
    try:
        root.load_analysis(saved)
        active = root.active_protocol
        picker_button = next(w for w in descendants(root.analysis_panel)
                             if isinstance(w, ttk.Button) and w.cget('text') == '选择解析协议')
        picker_button.invoke()
        picker = root.windows.open_windows['选择解析协议']
        settle(root, lambda: not picker.running)
        tree = next(w for w in descendants(picker) if isinstance(w, ttk.Treeview))
        assert not hasattr(picker, 'status_entry')
        assert not any(isinstance(w, ttk.Button) and w.cget('text') in ('复制', '取消')
                       for w in descendants(picker))
        assert str(tree.cget('selectmode')) == 'extended'
        assert len(tree.get_children()) == 3, picker.status.get()
        chosen = tuple(row for row in tree.get_children() if tree.set(row, 'frequency') in ('500 ms', '1000 ms'))
        tree.selection_set(chosen)
        settle(root, lambda: len(tree.selection()) == 2)
        confirm = next(w for w in descendants(picker)
                       if isinstance(w, ttk.Button) and w.cget('text') == '应用')
        confirm.invoke()
        assert not picker.winfo_exists() and root.current_page == '数据分析'
        assert root.protocol_explicit and {group['frequency'] for group in root.protocol['messages']} == {50, 100}
        assert root.active_protocol is active and root.decoder.protocol is active
        assert '测试解析协议' in root.protocol_label.get()
        summary = root.summary.get().split('  |  ')
        assert summary[1].endswith('个报文') and summary[2].startswith(active['name'])
        assert '～' in summary[3]
        assert root.info_scrollbar.winfo_manager() == 'pack'

        root.paths = [raw]
        root.file_info = [{'columns': [('data', 'binary')]}]
        requested = []
        monkeypatch.setattr(root, 'build_batch',
                            lambda column, files: requested.append((column, root.protocol)))
        root.start_import()
        assert requested == [('data', root.protocol)]

        picker_button.invoke()
        picker = root.windows.open_windows['选择解析协议']
        settle(root, lambda: not picker.running)
        tree = next(w for w in descendants(picker) if isinstance(w, ttk.Treeview))
        assert set(tree.selection()) == set(chosen)
        picker.close()
        root.windows.protocols()
        editor = root.windows.open_windows['协议编辑器']
        settle(root, lambda: not editor.running)
        assert not any(w.cget('text') == '应用' for w in descendants(editor) if isinstance(w, ttk.Button))
    finally:
        root.close_app()



def test_analysis_protocol_picker_rejects_overlapping_versions(tmp_path, monkeypatch):
    import copy
    from test_presets import protocol

    library = tmp_path/'protocols'
    library.mkdir()
    old = protocol()
    old['vehicle_mapping'] = {'PM19670': {'protocol_id': '1'}}
    new = copy.deepcopy(old)
    new['version'] = 'v2'
    new['messages'][0]['signals'][0]['byte_offset'] = 4
    for draft in (old, new):
        (library/(draft['version']+'.json')).write_text(json.dumps(draft), encoding='utf-8')
    monkeypatch.setattr(app, 'BASE', tmp_path)
    warnings = []
    monkeypatch.setattr(app.messagebox, 'showwarning', lambda title, text, **kwargs: warnings.append((title, text)))
    root = app.App()
    try:
        root.show_page('数据分析')
        root.windows.choose_analysis_protocol()
        picker = root.windows.open_windows['选择解析协议']
        settle(root, lambda: not picker.running)
        tree = next(w for w in descendants(picker) if isinstance(w, ttk.Treeview))
        entries = tree.get_children()
        assert len(entries) == 2, picker.status.get()
        tree.selection_set(entries)
        root.update()
        confirm = next(w for w in descendants(picker)
                       if isinstance(w, ttk.Button) and w.cget('text') == '应用')
        confirm.invoke()
        assert warnings[0][0] == '解析协议选择冲突'
        assert all(text in warnings[0][1] for text in ('v1', 'v2', '500 ms'))
        assert picker.winfo_exists() and root.protocol_selection is None
        assert len(root.workspace.listing('protocol')) == 2

        tree.selection_set(entries[0])
        root.update()
        confirm.invoke()
        assert not picker.winfo_exists() and root.protocol_selection is not None
    finally:
        root.close_app()



def test_new_protocol_shows_download_headers_and_resumes_after_layout(tmp_path, monkeypatch):
    from header_form import HeaderRuleForm

    (tmp_path/'header-presets.json').write_text(json.dumps(PRESETS), encoding='utf-8')
    monkeypatch.setattr(app, 'BASE', tmp_path)
    root = app.App()
    try:
        line = root.workspace.save_line('苏州3号线')
        root.windows.protocols()
        editor = root.windows.open_windows['协议编辑器']
        settle(root, lambda: not editor.running)
        open_setup = next(w for w in descendants(editor)
                          if isinstance(w, ttk.Button) and w.cget('text') == '新增协议组')

        def setup_window():
            return next(w for w in editor.winfo_children() if isinstance(w, tk.Toplevel)
                        and w.title() == '新增协议组')

        def button(parent, text):
            return next(w for w in descendants(parent) if isinstance(w, ttk.Button) and w.cget('text') == text)

        open_setup.invoke()
        setup = setup_window()
        line_box, header_box = [w for w in descendants(setup) if isinstance(w, ttk.Combobox)]
        original = PRESETS['suzhou3']['name']
        assert set(header_box['values']) == {item['name'] for _, item in root.workspace.listing('header')}
        line_box.set('苏州3号线')
        header_box.set(original)
        header_box.event_generate('<<ComboboxSelected>>')
        root.update()
        assert button(setup, '继续').instate(['disabled'])
        assert button(setup, '配置所选协议头').instate(['!disabled'])

        header_box.set(PRESETS['shenzhen12']['name'])
        header_box.event_generate('<<ComboboxSelected>>')
        root.update()
        assert button(setup, '继续').instate(['!disabled'])
        header_box.set(original)
        header_box.event_generate('<<ComboboxSelected>>')
        root.update()
        button(setup, '配置所选协议头').invoke()
        root.update()
        assert not setup.winfo_exists()
        tabs = next(w for w in editor.winfo_children() if isinstance(w, ttk.Notebook))
        header_page = editor.nametowidget(tabs.select())
        assert tabs.tab(header_page, 'text') == '协议头'
        form = next(w for w in descendants(header_page) if isinstance(w, HeaderRuleForm))
        assert form.layout_enabled.get() and not form.layout_vars['payloadStart'].get()
        form.layout_vars['payloadStart'].set('20')
        button(header_page, '保存').invoke()
        root.update()

        resumed = setup_window()
        line_box, header_box = [w for w in descendants(resumed) if isinstance(w, ttk.Combobox)]
        assert line_box.get() == '苏州3号线' and header_box.get() == original + '（分析）'
        assert root.workspace.get('header', 'suzhou3').get('layout') is None
        requests = []
        monkeypatch.setattr(root.windows, 'edit_protocol',
                            lambda _parent, line_key, header_key, protocol, _refresh:
                            requests.append((line_key, header_key, protocol)))
        button(resumed, '继续').invoke()
        line_key, header_key, protocol = requests[0]
        assert line_key == line and header_key != 'suzhou3' and protocol['format'] == 'custom'
        assert protocol['headerDefinitions'][0]['layout']['payloadStart'] == 20
        core.validate_protocol(protocol)
    finally:
        root.close_app()



def test_new_suzhou5_protocol_recommends_analysis_header(tmp_path, monkeypatch):
    from pathlib import Path

    preset_path = Path(__file__).resolve().parents[1]/'header-presets.json'
    (tmp_path/'header-presets.json').write_bytes(preset_path.read_bytes())
    monkeypatch.setattr(app, 'BASE', tmp_path)
    root = app.App()
    try:
        line = root.workspace.save_line('苏州５号线')
        root.windows.protocols()
        editor = root.windows.open_windows['协议编辑器']
        settle(root, lambda: not editor.running)

        def button(parent, text):
            return next(w for w in descendants(parent) if isinstance(w, ttk.Button) and w.cget('text') == text)

        button(editor, '新增协议组').invoke()
        setup = next(w for w in editor.winfo_children() if isinstance(w, tk.Toplevel) and w.title() == '新增协议组')
        line_box, header_box = [w for w in descendants(setup) if isinstance(w, ttk.Combobox)]
        line_box.set('苏州５号线')
        line_box.event_generate('<<ComboboxSelected>>')
        root.update()
        assert header_box.get() == '苏州5号线包头'
        assert button(setup, '继续').instate(['!disabled'])

        header_box.set(PRESETS['suzhous1-guiyang2']['name'])
        header_box.event_generate('<<ComboboxSelected>>')
        root.update()
        assert button(setup, '继续').instate(['disabled'])
        recommended = button(setup, '使用推荐包头')
        assert recommended.winfo_ismapped()
        recommended.invoke()
        assert header_box.get() == '苏州5号线包头'
        assert button(setup, '继续').instate(['!disabled'])

        requests = []
        monkeypatch.setattr(root.windows, 'edit_protocol',
                            lambda _owner, line_key, header_key, protocol, _refresh:
                            requests.append((line_key, header_key, protocol)))
        button(setup, '继续').invoke()
        line_key, header_key, protocol = requests[0]
        assert line_key == line and header_key == 'suzhou5'
        assert protocol['headerDefinitions'][0]['layout']['payloadStart'] == 20
    finally:
        root.close_app()



def test_protocol_catalog_double_click_copy_delete_and_toolbar(tmp_path, monkeypatch):
    from tkinter import simpledialog
    from test_presets import protocol
    import desktop_windows as ui
    import protocol_editor

    monkeypatch.setattr(app, 'BASE', tmp_path)
    monkeypatch.setattr(simpledialog, 'askstring', lambda *_args, **_kwargs: '复制的新协议')
    confirm = []
    monkeypatch.setattr(ui.messagebox, 'askyesno',
                        lambda _title, text, **_kwargs: confirm.append(text) or True)
    root = app.App()
    try:
        original = protocol()
        original['messages'].append(dict(protocol_id='2', frequency=50, package_order=1,
                                         signals=[dict(id='s3', name='第二组速度', type='u8', byte_offset=0)]))
        key = root.workspace.import_legacy_protocol(original)
        root.windows.protocols()
        page = root.pages['协议编辑器']
        settle(root, lambda: not page.running)
        tree = next(w for w in descendants(page) if isinstance(w, ttk.Treeview) and 'version' in w['columns'])
        assert tree['columns'] == ('city', 'line', 'header', 'name', 'version')
        assert tree.heading('name', 'text') == '协议组名称'
        tabs = next(w for w in descendants(page) if isinstance(w, ttk.Notebook))
        assert tabs.tab(tabs.tabs()[0], 'text') == '线路协议组'
        assert tree.get_children() == (key,)
        row = key

        def button(text):
            return next(w for w in descendants(tree.master.master) if isinstance(w, ttk.Button) and w.cget('text') == text)

        city = next(w for w in descendants(page) if isinstance(w, ttk.Combobox) and w.get() == '全部城市')
        assert button('协议组对比').master == button('线路配置').master
        assert button('协议组对比').winfo_rootx() > city.winfo_rootx()
        tools = [button(label) for label in ('新增协议组', '编辑协议组', '复制协议组', '删除协议组', '刷新')]
        assert all(widget.master == tools[0].master for widget in tools)
        assert [widget.winfo_x() for widget in tools] == sorted(widget.winfo_x() for widget in tools)
        assert all(widget.instate(['disabled']) for widget in tools[1:4])
        assert 'date' not in tree['columns'] and tree.heading('version', 'text') == '版本'
        assert tree.set(row, 'version') == original['version']
        assert tree.bind('<Shift-F10>') and tree.bind('<Button-3>')

        x, y, width, height = tree.bbox(row)
        for time_ms in (100, 170):
            tree.event_generate('<ButtonPress-1>', x=x+min(width//2, 10), y=y+height//2, time=time_ms)
            tree.event_generate('<ButtonRelease-1>', x=x+min(width//2, 10), y=y+height//2, time=time_ms+10)
        root.update()
        editor = next(w for w in page.winfo_children() if isinstance(w, protocol_editor.Editor))
        before = root.workspace.get('protocol_index', key)
        assert before['import_date'] in editor.metadata_text.get()
        editor.commit()
        assert not editor.winfo_exists()
        assert 'last_edited' not in root.workspace.get('protocol_index', key)
        tree.selection_set(row)
        root.update()
        button('编辑协议组').invoke()
        editor = next(w for w in page.winfo_children() if isinstance(w, protocol_editor.Editor))
        editor.p['messages'][0]['signals'][0]['byte_offset'] = 4
        editor.version.set('已修改版本')
        editor.commit()
        edited = root.workspace.get('protocol_index', key)
        assert edited['import_date'] == before['import_date']
        assert edited['last_edited'] and not editor.winfo_exists()
        assert tree.set(row, 'version') == '已修改版本'
        assert root.workspace.get('protocol', key)['protocol']['messages'][0]['signals'][0]['byte_offset'] == 4
        assert len(root.workspace.listing('protocol_index')) == 1

        tree.selection_set(row)
        tree.focus_force()
        root.update()
        tree.event_generate('<Return>')
        reopened = next(w for w in page.winfo_children() if isinstance(w, protocol_editor.Editor))
        reopened.destroy()
        tree.selection_set(row)
        root.update()
        assert all(widget.instate(['!disabled']) for widget in tools[1:4])
        button('复制协议组').invoke()
        copy_key = tree.selection()[0]
        copied = root.workspace.get('protocol', copy_key)['protocol']
        assert copy_key != key and copied['name'] == '复制的新协议' and copied['version'] == edited['version']
        assert [group['protocol_id'] for group in copied['messages']] == ['1', '2']
        root.update()
        button('删除协议组').invoke()
        assert '全部协议' in confirm[0]
        assert root.workspace.get('protocol', copy_key) is None
        assert root.workspace.get('protocol', key) is not None
    finally:
        root.close_app()


def test_analysis_file_list_has_one_window_and_local_disk_entry():
    root = app.App()
    try:
        root.show_page('数据分析')
        root.file_info = [dict(path='input.parquet', rows=1, size=32)]
        root.update_file_list_button()
        root.file_list_button.invoke()
        first = root.files_window
        root.file_list_button.invoke()
        assert root.files_window is first and first.winfo_exists()
        first.destroy()
        root.file_list_button.invoke()
        assert root.files_window is not first and root.files_window.winfo_exists()
        root.files_window.destroy()
        button = next(w for w in descendants(root) if isinstance(w, ttk.Button)
                      and w.cget('text') == '分析管理')
        button.invoke()
        local = root.windows.open_windows['分析管理']
        assert all(w.cget('text')!='打开已有分析' for w in descendants(root) if isinstance(w,ttk.Button))
        assert any(w.cget('text')=='导入分析' for w in descendants(local) if isinstance(w,ttk.Button))
        assert not any(isinstance(w, ttk.Notebook) for w in descendants(local))
    finally:
        root.close_app()


def test_analysis_dialogs_start_at_tool_root_and_results_scroll(tmp_path, monkeypatch):
    selected = []
    def dialog(**kwargs):
        selected.append(kwargs['initialdir'])
        return ''
    monkeypatch.setattr(app.filedialog, 'askopenfilenames', dialog)
    monkeypatch.setattr(app.filedialog, 'askopenfilename', dialog)
    root = app.App()
    try:
        root.choose_files()
        root.choose_analysis()
        assert selected == [str(tmp_path), str(tmp_path)]
        root.show_page('数据分析')
        root.tabs.select(root.info_tab)
        root.set_text(root.info, '\n'.join(f'Line {i}' for i in range(100)))
        root.update()
        assert root.info_scrollbar.winfo_ismapped()
        assert root.info_scrollbar.get() == root.info.yview()
        root.info.yview_moveto(.5)
        root.update()
        assert root.info_scrollbar.get()[0] > 0
        assert root.info.cget('state') == 'disabled'
    finally:
        root.close_app()
