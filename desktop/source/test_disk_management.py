from pathlib import Path
import os
import shutil
import sqlite3
import threading
import time
from tkinter import ttk

import pyarrow as pa
import pyarrow.parquet as pq

import app
import core
import desktop_windows as ui
from agent_client import AgentError
from test_core import packet


def widgets(root, kind):
    for child in root.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from widgets(child, kind)


def buttons(root):
    return {w.cget('text'): w for w in widgets(root, ttk.Button)}


def wait(root, condition):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        root.update()
        if condition():
            return
        time.sleep(.01)
    assert condition()


def test_local_disk_actions_on_real_batch(tmp_path, monkeypatch):
    source = tmp_path / 'input.parquet'
    pq.write_table(pa.table({'data': [packet()]}), source)
    second_source = tmp_path / 'second.parquet'
    shutil.copyfile(source,second_source)
    sources = [source,second_source]
    for index in range(3,7):
        extra = tmp_path / f'input-{index}.parquet'
        shutil.copyfile(source,extra)
        sources.append(extra)
    inputs = [core.inspect_file(path) for path in sources]
    monkeypatch.setattr(app,'BASE',tmp_path)
    root = app.App()
    try:
        protocol = core.default_protocol()
        result, _ = root.workspace.new_batch(inputs, 'data', protocol, threading.Event(), lambda *_: None)
        key = result.parent.name
        active = result.parent
        cache = Path(str(result) + '.signals.sqlite')
        cache.write_bytes(b'fixture')
        opened, folders, errors = [], [], []
        monkeypatch.setattr(os, 'startfile', folders.append)
        monkeypatch.setattr(ui.messagebox, 'askyesno', lambda *a, **k: True)
        monkeypatch.setattr(ui.messagebox, 'showerror', lambda title, text, **k: errors.append(text))
        monkeypatch.setattr(root, 'load_analysis', lambda path, **_options: opened.append(path))
        monkeypatch.setattr(root, 'show_protocol_match', lambda: None)
        monkeypatch.setattr(root, 'begin_issue_scan', lambda *a, **k: None)
        root.windows.local_disks()
        win = root.windows.open_windows['分析管理']
        tree = next(widgets(win, ttk.Treeview))
        actions = buttons(win)

        def choose(batch_key):
            tree.selection_set(batch_key)
            root.update()

        assert actions['打开分析'].instate(['disabled'])
        assert {'备份明细','刷新','复制'}.isdisjoint(actions)
        assert not hasattr(win,'status_entry')
        choose(key)
        assert actions['重试未完成'].instate(['disabled'])
        external = tmp_path / 'external.railview'
        shutil.copyfile(result,external)
        external_cache = external.with_name(external.name+'.signals.sqlite')
        root.db_path = external
        with sqlite3.connect(external_cache) as db:
            db.execute('CREATE TABLE values_cache (value TEXT)')
            db.execute("INSERT INTO values_cache VALUES ('fixture')")
        x,y,_,_=tree.bbox(key,'created')
        for timestamp in (1000,1100):
            tree.event_generate('<ButtonPress-1>',x=x+5,y=y+5,time=timestamp)
            tree.event_generate('<ButtonRelease-1>',x=x+5,y=y+5,time=timestamp+10)
        assert not opened
        detail = next(w for w in win.winfo_children() if isinstance(w,ui.tk.Toplevel) and w.title()=='备份明细')
        file_table = next(widgets(detail,ttk.Treeview))
        backup, second, *_ = root.workspace.get('batch',key)['files']
        assert len(file_table.get_children())==6
        width,height=detail.minsize()
        detail.geometry(f'{width}x{height}')
        root.update()
        for index in range(5):
            _,row_top,_,row_height=file_table.bbox(str(index))
            assert row_top+row_height <= file_table.winfo_height()
        assert file_table.item('0','values')==(Path(backup['path']).name,ui.size(backup['size']),'已记录')
        cards = {widget['text'] for widget in widgets(detail,ttk.LabelFrame)}
        assert {'分析状态','源文件数','源文件合计','已记录校验值','分析占用'} <= cards
        labels = {widget['text'] for widget in widgets(detail,ttk.Label)}
        assert {'批次目录','分析文件','缓存文件','相对备份路径'} <= labels
        assert {'批次目录（公共前缀）','信号缓存路径','备份路径'}.isdisjoint(labels)
        assert any('磁盘剩余' in label and f'分析文件 {ui.size(result.stat().st_size)}' in label
                   and f'信号缓存 {ui.size(cache.stat().st_size)}' in label for label in labels)
        values = [widget.get() for widget in widgets(detail,ttk.Entry)]
        assert values.count(str(active))==1
        entries = set(values)
        assert {str(source),str(Path(backup['path'])),backup['sha256'],result.name,cache.name} <= entries
        assert {str(external),str(external_cache),str(result),str(cache),str(active / backup['path'])}.isdisjoint(entries)
        file_table.selection_set('1')
        root.update()
        entries = {widget.get() for widget in widgets(detail,ttk.Entry)}
        assert {str(second_source),str(Path(second['path'])),second['sha256']} <= entries
        assert str(source) not in entries
        detail.destroy()
        actions['打开目录'].invoke()
        assert folders == [active]
        actions['打开分析'].invoke()
        assert opened == [result] and not win.winfo_exists()
        root.windows.local_disks()
        win = root.windows.open_windows['分析管理']
        tree = next(widgets(win,ttk.Treeview))
        actions = buttons(win)
        choose(key)
        actions['清理批次缓存'].invoke()
        assert not cache.exists() and result.exists()
        assert tree.selection() == (key,)
        actions['用当前协议重建'].invoke()
        wait(root, lambda: len(tree.get_children()) == 2)
        child_key = next(k for k in tree.get_children() if k != key)
        assert root.workspace.get('batch', child_key)['parent_batch'] == key
        pending = root.workspace.get('batch', child_key)
        pending['state'] = '分析失败'
        root.workspace.put('batch', child_key, pending)
        root.windows.local_disks()
        choose(child_key)
        actions['重试未完成'].invoke()
        wait(root, lambda: tree.set(child_key, 'state') == '完成')
        assert root.workspace.get('batch', child_key)['state'] == '完成'

        choose(key)
        root.db_path = result
        actions['删除批次'].invoke()
        assert result.exists() and errors
        root.db_path = external
        actions['删除批次'].invoke()
        assert not active.exists() and source.exists()
        actions['当前打开文件的占用'].invoke()
        detail = next(w for w in root.winfo_children()
                      if hasattr(w, 'title') and w.title() == '文件和磁盘管理')
        buttons(detail)['清理当前分析的信号缓存'].invoke()
        with sqlite3.connect(external_cache) as db:
            assert db.execute('SELECT count(*) FROM values_cache').fetchone()[0] == 0
        assert root.db_path.is_file()
        detail.destroy()
        requested = []
        def choose_import(**options):
            requested.append(options['parent'])
            return str(external) if len(requested)==2 else ''
        monkeypatch.setattr(app.filedialog,'askopenfilename',choose_import)
        actions['导入分析'].invoke()
        assert win.winfo_exists()
        actions['导入分析'].invoke()
        assert requested == [win,win] and opened[-1] == str(external) and not win.winfo_exists()
    finally:
        root.close_app()


def test_agent_disk_ui_preview_delete_and_http_login(monkeypatch):
    root = app.App()
    try:
        root.workspace.put('site', 'fixture', dict(name='测试站点', mode='http'))
        calls, confirms, notices = [], [], []
        items = [dict(id='free', name='可删 ZIP', line='line', bytes=8, finished='2026-11-29T03:00:00Z',
                      locked=False, file='free.zip'),
                 dict(id='locked', name='下载中', line='line', bytes=8, finished=None,
                      locked=True, file='locked.zip')]
        endpoint = '/api/system/results'
        cleanup = '/api/system/tasks/older-than-30-days'

        class Client:
            site = {'mode': 'http'}
            logged_in = False

            def api(self, path, data=None):
                calls.append((path, data))
                if path == '/api/system/login':
                    assert data == {'token': 'fixture-token'}
                    self.logged_in = True
                    return {}
                if not self.logged_in:
                    raise AgentError('请先验证管理口令', 403)
                if path == endpoint:
                    return dict(items=list(items), directory='/fixture/jobs', bytes=16, retentionDays=90,
                                retentionBytes=1024, disk={'usable': 4096})
                if path == endpoint + '/free/delete':
                    assert data == {'confirmation': 'delete-result'}
                    items.pop(0)
                    return {}
                assert path == cleanup
                if data is None:
                    return dict(eligible=1, inUse=1)
                assert data == {'confirmation': 'delete-old-tasks'}
                return dict(removed=1, inUse=1, failures=[])

        client = Client()
        monkeypatch.setattr(root.windows, 'client', lambda key: client)
        monkeypatch.setattr(ui.simpledialog, 'askstring', lambda *a, **k: 'fixture-token')
        monkeypatch.setattr(ui.messagebox, 'askyesno', lambda title, text, **k: confirms.append(text) or True)
        monkeypatch.setattr(ui.messagebox, 'showinfo', lambda title, text, **k: notices.append(text))
        root.windows.agent_disks('fixture')
        win = root.windows.open_windows['Agent 磁盘管理 · 测试站点']
        tree = next(widgets(win, ttk.Treeview))
        actions = buttons(win)
        wait(root, lambda: len(tree.get_children()) == 2)
        assert tree.set('free', 'finished') == '2026-11-29 11:00:00'
        tree.selection_set('locked')
        root.update()
        assert actions['仅删除所选 ZIP'].instate(['disabled'])
        tree.selection_set('free')
        root.update()
        actions['仅删除所选 ZIP'].invoke()
        wait(root, lambda: tree.get_children() == ('locked',))
        assert '任务记录会保留' in confirms[0]
        actions['清理 30 天前任务…'].invoke()
        wait(root, lambda: bool(notices) and not win.running)
        assert '可清理 1 条' in confirms[1] and '已删除 1 条' in notices[0]
        assert calls.index((cleanup, None)) < calls.index((cleanup, {'confirmation': 'delete-old-tasks'}))
        actions['刷新结果'].invoke()
        wait(root, lambda: not win.running)
    finally:
        root.close_app()
