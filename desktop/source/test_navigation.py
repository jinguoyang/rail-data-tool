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
        assert download.sample_button.instate(['!disabled'])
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
