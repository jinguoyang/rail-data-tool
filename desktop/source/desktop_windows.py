"""Native download, site, protocol and disk management windows."""
from decimal import Decimal, InvalidOperation
import dialogs as messagebox
import traceback
import difflib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import threading
import time
import tkinter as tk
from ui_commands import bind_action, menu_button, tree_actions
from tkinter import filedialog, font, simpledialog, ttk
from workspace import archive_queries
import uuid

from agent_client import Agent
from agent_update import ensure_current
from datetime_picker import DateTimePicker
from notebook_tabs import Notebook
import core
import protocol_editor
import windows_credentials
from ssh_connection import jump_credential_key
from site_service import detect, detected_site, operate


FORMATS = {'raw': '原始 BIN', 'parquet': '命中记录 Parquet', 'source': '原始 Parquet'}
ANALYSIS_HEADER_BY_LINE = {'苏州5号线': 'suzhou5', '苏州五号线': 'suzhou5'}
HISTORY_COLUMNS = (('created','创建时间',160),('line','协议包头',180),
                   ('format','格式',122),('state','状态',82),('progress','进度',105),('message','说明',285))
STATES = dict(QUEUED='排队', RUNNING='运行中', CANCELLING='取消中', SUCCEEDED='完成', PARTIAL='部分成功',
              EMPTY='无可读文件', NO_MATCH='无命中', FAILED='失败', CANCELLED='已取消', INTERRUPTED='中断', EXPIRED='已过期')


def button(parent, label, callback):
    ttk.Button(parent, text=label, command=callback).pack(side='left', padx=(0, 6), pady=4)


def field(parent, row, label, value='', choices=None, width=40):
    ttk.Label(parent, text=label).grid(row=row, column=0, sticky='w', padx=(0, 8), pady=4)
    var = tk.StringVar(value=value)
    if choices is None:
        widget = ttk.Entry(parent, textvariable=var, width=width)
    else:
        widget = ttk.Combobox(parent, textvariable=var, values=choices, state='readonly', width=width)
    widget.grid(row=row, column=1, sticky='ew', pady=4)
    return var, widget


def selected(tree):
    rows = tree.selection()
    return rows[0] if rows else None


def size(value):
    return f'{(value or 0)/1024**2:,.1f} MiB'


def task_display_time(value):
    from datetime import datetime, timedelta, timezone
    if not value:
        return '—'
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        return value
    if date.tzinfo:
        date = date.astimezone(timezone(timedelta(hours=8)))
    return date.strftime('%Y-%m-%d %H:%M:%S')


def format_task_details(task):
    from preview_result import timestamp

    def display(value, fallback='—'):
        return fallback if value is None or value == '' else str(value)

    def selections(field):
        return '、'.join(map(str, query.get(field) or [])) or '不限'

    def count(value):
        return '—' if value is None else f'{value:,}'

    def bytes_text(value):
        return '—' if value is None else f'{size(value)}（{count(value)} 字节）'

    query = task.get('query') or {}
    details = task.get('details') or {}
    protocol = details.get('protocol') or {}
    header = query.get('header') or {}
    state, output = task.get('state'), query.get('format')
    lines = ['任务概况（UTC+08:00）',
             f"任务编号　{display(task.get('id'))}",
             f"任务状态　{display(STATES.get(state, state))}",
             f"状态说明　{display(task.get('message'))}",
             f"创建时间　{task_display_time(task.get('created'))}",
             f"完成时间　{task_display_time(task.get('finished'))}",
             '', '下载条件', f"输出格式　{display(FORMATS.get(output, output))}"]
    if output == 'source':
        lines.append('筛选条件　直接导出所选范围内的已完成 Parquet 文件')
    else:
        lines.extend([
            f"协议包头　{display(protocol.get('name') or header.get('name') or query.get('line'))}",
            f"包头版本　{display(protocol.get('version') or header.get('version'))}",
            f"报文时间　{display(query.get('start'), '不限')} 至 {display(query.get('end'), '不限')}",
            f"车辆编号　{selections('vehicles')}",
            f"报文类型　{selections('types')}",
            f"包序号　　{selections('packages')}",
        ])
    paths = query.get('hdfsPaths') or query.get('paths')
    if paths:
        lines.extend(['HDFS 路径', *(f'  {path}' for path in paths)])
    elif query.get('scanStart') or query.get('scanEnd'):
        lines.append(f"扫描日期　{display(query.get('scanStart'))} 至 {display(query.get('scanEnd'))}")
    lines.extend(['', '处理结果',
                  f"文件进度　{count(task.get('completedFiles'))} / {count(task.get('files'))}",
                  f"输入大小　{bytes_text(task.get('inputBytes'))}",
                  f"结果大小　{bytes_text(task.get('outputBytes'))}"])
    if output != 'source':
        lines.extend([f"扫描行数　{count(task.get('rows'))}",
                      f"命中行数　{count(task.get('matched'))}",
                      f"异常行数　{count(task.get('badRows'))}"])
    if task.get('sha256'):
        lines.append(f"结果 SHA-256　{task['sha256']}")
    if task.get('missingDates'):
        lines.append(f"缺失日期　{'、'.join(task['missingDates'])}")
    scan = details.get('scan') or {}
    if details.get('reason') or scan or details.get('sourcePreview'):
        lines.extend(['', '扫描诊断'])
        if details.get('reason'):
            lines.append(str(details['reason']))
        if scan.get('earliest') is not None or scan.get('latest') is not None:
            lines.append(f"识别到的报文时间　{timestamp(scan.get('earliest'))} 至 {timestamp(scan.get('latest'))}")
        for field, label in [('outsideTime', '时间不符'), ('otherVehicle', '车辆不符'),
                             ('otherType', '类型不符'), ('otherPackage', '包序号不符')]:
            if field in scan:
                lines.append(f'{label}　{count(scan[field])}')
        if details.get('sourcePreview'):
            lines.extend(['扫描文件示例', *(f'  {path}' for path in details['sourcePreview'])])
    return '\n'.join(lines)


class BackgroundTasks:
    """Shared status and worker queue for embedded pages and auxiliary windows."""
    def initialize_tasks(self, *, show_status=True):
        self.status = tk.StringVar()
        if show_status:
            statusbar = ttk.Frame(self,padding=(10,4))
            statusbar.pack(side='bottom',fill='x')
            self.status_entry = messagebox.StatusLabel(statusbar,self.status,anchor='w',relief='sunken',padding=(4,3))
            self.status_entry.pack(side='left',fill='x',expand=True)

            def copy_status():
                self.clipboard_clear()
                self.clipboard_append(self.status.get())

            ttk.Button(statusbar,text='复制',width=6,command=copy_status).pack(side='right',padx=(6,0))
        self.jobs = queue.Queue()
        self.running = False
        self.stop = threading.Event()
        self.poll_id = self.after(100, self.poll)

    def close(self):
        self.stop.set()
        self.after_cancel(self.poll_id)
        self.destroy()

    def poll(self):
        try:
            while True:
                callback, value = self.jobs.get_nowait()
                callback(value)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.poll_id = self.after(100, self.poll)

    def progress(self, message):
        """Queue worker progress for display on the Tk main thread."""
        self.jobs.put((lambda value:self.status.set(value),message))

    def run(self, fn, done, text='正在读取Agent…', on_error=None):
        if self.running:
            return
        self.running = True
        self.stop.clear()
        if text is not None:
            self.status.set(text)
        def finished(result):
            self.running = False
            if text is not None:
                self.status.set('就绪')
            done(result)
        def worker():
            try:
                self.jobs.put((finished, fn()))
            except Exception as exc:
                details=traceback.format_exc()
                def display_error(_value, error=exc, detail=details):
                    self.running=False
                    self.status.set('操作失败：'+str(error).splitlines()[0][:160]+'（详情见弹窗）')
                    if on_error:
                        on_error(error)
                    else:
                        DesktopWindows.text_window(self,'操作失败 · 诊断详情',detail)
                self.jobs.put((display_error,None))
        threading.Thread(target=worker, daemon=True).start()


class Window(BackgroundTasks, tk.Toplevel):
    def __init__(self, parent, name, dimensions, *, show_status=True):
        super().__init__(parent)
        self.title(name)
        self.geometry(dimensions)
        self.transient(parent.winfo_toplevel())
        self.initialize_tasks(show_status=show_status)
        self.protocol('WM_DELETE_WINDOW', self.close)


class Page(BackgroundTasks, ttk.Frame):
    """A persistent module hosted inside the application's main content area."""
    def __init__(self, parent, name):
        super().__init__(parent)
        self.page_name = name
        self.initialize_tasks()


class DesktopWindows:
    def __init__(self, app):
        self.app = app
        self.workspace = app.workspace
        self.clients = {}
        self.open_windows = {}
        self.analysis_protocol_rows = None

    def close(self):
        for win in self.open_windows.values():
            if win.winfo_exists():
                win.close()
        for agent in self.clients.values():
            agent.close()

    def open(self, name, cls, dimensions, **options):
        current = self.open_windows.get(name)
        if current and current.winfo_exists():
            current.lift()
            return current, False
        win = cls(self.app, name, dimensions, **options)
        self.open_windows[name] = win
        return win, True

    def open_page(self, name, cls=Page):
        current = self.open_windows.get(name)
        if current and current.winfo_exists():
            self.app.show_page(name)
            return current, False
        page = cls(self.app.page_host, name)
        self.open_windows[name] = page
        self.app.pages[name] = page
        self.app.show_page(name)
        return page, True

    def client(self, key):
        site = self.workspace.get('site', key)
        if not site:
            raise ValueError('请先在Agent管理中添加并选择Agent')
        agent = self.clients.get(key)
        if not agent or agent.site != site:
            if agent:
                agent.close()
            agent = Agent(site,key)
            self.clients[key] = agent
        return agent

    def site_key(self):
        return self.workspace.get('settings', 'last_site', '')

    def choose_site(self, parent, callback=None):
        options = {}
        choice = ttk.Combobox(parent,state='readonly',width=34)
        def refresh():
            preferred = options.get(choice.get()) or self.site_key()
            options.clear()
            options.update({item['name']:key for key,item in self.workspace.listing('site')})
            choice.configure(values=list(options))
            match = next((label for label,key in options.items() if key == preferred),'')
            choice.set(match or next(iter(options),''))
        choice.configure(postcommand=refresh)
        refresh()
        def chosen():
            return options.get(choice.get(), '')
        def update(_event):
            self.workspace.put('settings', 'last_site', chosen())
            if callback:
                callback()
        choice.bind('<<ComboboxSelected>>', update)
        return choice, chosen

    def download(self):
        win, created = self.open_page('数据下载', DownloadWindow)
        if created:
            win.build(self)

    def sites(self):
        win, created = self.open('Agent管理', Window, '1020x760')
        if not created:
            return
        self.site_form(win)
        win.update_idletasks()
        minimum_height=max(760,win.winfo_reqheight())
        win.minsize(1020,minimum_height)
        win.geometry(f'1020x{minimum_height}')

    def lines(self):
        win, created = self.open('线路配置', Window, '1040x640', show_status=False)
        if created:
            self.line_form(win)

    def protocols(self):
        win, created = self.open_page('协议编辑器')
        if created:
            self.protocol_form(win)

    def local_disks(self):
        win, created = self.open('分析管理', Window, '1100x640', show_status=False)
        if created:
            body = ttk.Frame(win, padding=8)
            body.pack(fill='both', expand=True)
            win.refresh_batches = self.batch_form(win, body)
        else:
            win.refresh_batches()

    def agent_disks(self, site_key):
        site = self.workspace.get('site', site_key)
        if not site or not site.get('deployed', True):
            return
        title = 'Agent 磁盘管理 · ' + site['name']
        win, created = self.open(title, Window, '1100x640')
        if created:
            body = ttk.Frame(win, padding=8)
            body.pack(fill='both', expand=True)
            self.result_form(win, body, site_key)

    def batch_form(self, win, local):
        summary = ttk.Label(local, style='Note.TLabel', padding=(4, 4))
        summary.pack(fill='x')
        actions = ttk.Frame(local)
        actions.pack(fill='x')
        tools = ttk.Frame(local)
        tools.pack(fill='x')
        action_buttons = {}
        batches = {}
        tree = self.app.tree(local, [('created','创建时间',155),('line','线路',110),('version','协议版本',120),
                                    ('files','源文件数',80),('state','分析状态',110),('bytes','总占用',100)])
        def refresh():
            current = selected(tree)
            tree.delete(*tree.get_children())
            batches.clear()
            batches.update(self.workspace.listing('batch'))
            total = 0
            for key, batch in reversed(batches.items()):
                root = self.workspace.batch_directory(key)
                used = sum(p.stat().st_size for p in root.rglob('*') if p.is_file())
                total += used
                values = (batch['created'], (batch.get('selection') or {}).get('line', ''),
                          batch.get('protocol_version',batch.get('protocol',{}).get('version','')),len(batch['files']),batch['state'],size(used))
                tree.insert('', 'end', iid=key, values=values)
            free = shutil.disk_usage(self.workspace.base).free
            summary.configure(text=f'{len(batches)} 个批次 · 批次占用 {size(total)} · 数据盘可用 {size(free)}')
            if current and tree.exists(current):
                tree.selection_set(current)
            update_actions()

        def cache_files(root):
            return [path for path in root.glob('*.railview.signals.sqlite*') if path.is_file()]

        def update_actions(_event=None):
            key = selected(tree)
            batch = batches.get(key)
            available = {}
            if batch and not self.app.busy:
                root = self.workspace.batch_directory(key)
                available = {
                    'open': (root / batch['analysis']).is_file(),
                    'folder': root.is_dir(),
                    'retry': batch['state'] != '完成',
                    'rebuild': bool(batch['files']) and all((root / f['path']).is_file() for f in batch['files']),
                    'cache': bool(cache_files(root)), 'delete': True,
                }
            for action, widget in action_buttons.items():
                widget.state(['!disabled'] if available.get(action) else ['disabled'])

        def refresh_after_analysis():
            if self.app.busy:
                win.after(200, refresh_after_analysis)
            else:
                refresh()

        def show_backup(event):
            key = tree.identify_row(event.y)
            if tree.identify_region(event.x,event.y) != 'cell' or key not in batches:
                return
            tree.selection_set(key)
            self.backup_details(win, self.workspace.batch_directory(key), batches[key])
            return 'break'

        def operation(action):
            key = selected(tree)
            if not key or self.app.busy:
                return
            update_actions()
            if action_buttons[action].instate(['disabled']):
                return
            batch = batches[key]
            root = self.workspace.batch_directory(key)
            target = root / batch['analysis']
            try:
                if action == 'open' and target.is_file():
                    self.app.load_analysis(target)
                    win.close()
                    return
                elif action == 'folder':
                    os.startfile(root)
                elif action == 'retry':
                    self.app.build_batch(batch['column'], batch['files'], key=key)
                    win.after(200, refresh_after_analysis)
                elif action == 'rebuild':
                    files = self.workspace.rebuild_inputs(key)
                    self.app.build_batch(batch['column'], files)
                    win.after(200, refresh_after_analysis)
                elif action == 'cache':
                    cache = cache_files(root)
                    if cache and messagebox.askyesno('清理缓存', '\n'.join(str(path) for path in cache), parent=win):
                        for path in cache:
                            path.unlink()
                elif action == 'delete':
                    is_open = self.app.db_path and Path(self.app.db_path).resolve().parent == root
                    if is_open:
                        raise ValueError('该批次正在使用，请先打开另一份分析或重新启动工具')
                    if any(Path(path).resolve().is_relative_to(root) for path in self.app.paths):
                        raise ValueError('待分析列表引用该批次，请先从文件列表移除')
                    files = [str(path.relative_to(root)) for path in root.rglob('*') if path.is_file()]
                    preview = '\n'.join(files[:18]) + (f'\n其余 {len(files)-18} 个文件' if len(files) > 18 else '')
                    if messagebox.askyesno('删除分析与原件备份',
                                           f'{root}\n{tree.item(key,"values")[-1]}\n\n{preview}', parent=win):
                        self.workspace.remove_batch(key)
                refresh()
            except (OSError, ValueError) as exc:
                messagebox.showerror('批次操作失败', str(exc), parent=win)

        def import_analysis():
            if not self.app.busy and self.app.choose_analysis(parent=win):
                win.close()

        button(actions, '导入分析', import_analysis)
        for parent, entries in (
            (actions, [('打开分析','open'), ('打开目录','folder')]),
            (tools, [('重试未完成','retry'), ('用当前协议重建','rebuild'), ('清理批次缓存','cache'), ('删除批次','delete')]),
        ):
            for label, action in entries:
                widget = ttk.Button(parent, text=label, command=lambda kind=action: operation(kind))
                widget.pack(side='left', padx=(0, 6), pady=4)
                action_buttons[action] = widget
        button(actions, '当前打开文件的占用', self.app.current_analysis_disk)
        tree.bind('<<TreeviewSelect>>', update_actions)
        tree.bind('<Double-1>', show_backup)
        refresh()
        return refresh

    def backup_details(self, parent, directory, batch):
        win = tk.Toplevel(parent)
        win.title('备份明细')
        win.withdraw()
        win.transient(parent)
        bind_action(win, '<Escape>', win.destroy)

        body = ttk.Frame(win,padding=12)
        body.pack(fill='both',expand=True)
        files = batch['files']
        verified = sum(bool(item.get('sha256')) for item in files)
        summary = ttk.Frame(body)
        summary.pack(fill='x',pady=(0,8))
        for label,value in (
            ('分析状态',batch['state']),
            ('源文件数',f'{len(files):,}'),
            ('源文件合计',size(sum(item['size'] for item in files))),
            ('已记录校验值',f'{verified:,} / {len(files):,}'),
        ):
            card = ttk.LabelFrame(summary,text=label,padding=(12,6))
            card.pack(side='left',fill='x',expand=True,padx=(0,6))
            ttk.Label(card,text=value).pack(anchor='w')

        def detail_field(panel, row, label, value=''):
            ttk.Label(panel,text=label).grid(row=row,column=0,sticky='w',padx=(0,10),pady=3)
            entry = ttk.Entry(panel)
            entry.insert(0,value)
            entry.state(['readonly'])
            entry.grid(row=row,column=1,sticky='ew',pady=3)
            return entry

        location = ttk.Frame(body)
        location.pack(fill='x',pady=(0,8))
        location.columnconfigure(1,weight=1)
        detail_field(location,0,'批次目录',str(directory))

        batch_info = ttk.LabelFrame(body,text='分析占用',padding=(10,4))
        batch_info.pack(fill='x',pady=(0,8))
        batch_info.columnconfigure(1,weight=1)
        analysis_path = Path(batch['analysis'])
        cache_path = analysis_path.with_name(analysis_path.name+'.signals.sqlite')
        detail_field(batch_info,0,'分析文件',str(analysis_path))

        def file_usage(path, label, missing):
            try:
                return f'{label} {size(path.stat().st_size)}'
            except FileNotFoundError:
                return missing
            except OSError:
                return f'{label}大小无法读取'

        analysis_usage = file_usage(directory / analysis_path,'分析文件','分析文件尚未生成')
        cache_usage = file_usage(directory / cache_path,'信号缓存','信号缓存尚未建立')
        detail_field(batch_info,1,'缓存文件',str(cache_path))
        if batch.get('parent_batch'):
            detail_field(batch_info,2,'重建自批次',batch['parent_batch'])
        if batch.get('error'):
            ttk.Button(batch_info,text='查看分析错误',
                       command=lambda:self.text_window(win,'分析错误',batch['error'])).grid(row=0,column=2,padx=(8,0))
        try:
            free = shutil.disk_usage(directory).free
            disk_usage = f'磁盘剩余 {free/1024**3:,.2f} GiB'
        except OSError:
            disk_usage = '磁盘剩余空间无法读取'
        ttk.Label(batch_info,text=f'{analysis_usage}  ·  {cache_usage}  ·  {disk_usage}').grid(
            row=3,column=0,columnspan=3,sticky='w',pady=3)

        file_detail = ttk.LabelFrame(body,text='所选文件',padding=(10,4))
        file_detail.pack(side='bottom',fill='x',pady=(8,0))
        file_detail.columnconfigure(1,weight=1)
        fields = [detail_field(file_detail,row,label) for row,label in
                  enumerate(('源文件','相对备份路径','归档来源','SHA-256'))]

        listing = ttk.LabelFrame(body,text='备份文件',padding=6)
        listing.pack(fill='both',expand=True)
        tree = self.app.tree(listing,[('name','备份文件名',400),('size','文件大小',110),('checksum','校验值',140)])
        tree.configure(height=5)
        for index,item in enumerate(files):
            tree.insert('','end',iid=str(index),values=(
                Path(item['path']).name,size(item['size']),'已记录' if item.get('sha256') else '等待备份'))

        def show_file(_event=None):
            key = selected(tree)
            if not key:
                return
            item = files[int(key)]
            values = (item['original'],str(Path(item['path'])),item.get('archive') or '—',
                      item.get('sha256') or '等待备份')
            for entry,value in zip(fields,values):
                entry.state(['!readonly'])
                entry.delete(0,'end')
                entry.insert(0,value)
                entry.xview_moveto(0)
                entry.state(['readonly'])

        tree.bind('<<TreeviewSelect>>',show_file)
        if files:
            tree.selection_set('0')
            tree.focus('0')
            show_file()

        # Include the fields, scrollbar and five complete rows in the minimum height.
        win.update_idletasks()
        minimum_height = body.winfo_reqheight() + 8
        win.minsize(690,minimum_height)
        win.geometry(f'960x{max(760,minimum_height)}')
        win.deiconify()

    @staticmethod
    def text_window(parent, title, content):
        return messagebox.text_window(parent,title,content)

    def show_site_detection(self, parent, site_key, secret, health, on_started=None, *, jump_secret=None):
        info = health['info']
        site = health['site']
        if health.get('passed'):
            message = '\n'.join(health['checks']) if site.get('jump') else '测试通过'
            messagebox.showinfo('测试通过',message,parent=parent)
            return
        location = f"{site['host']}  ·  {site['directory']}"
        popup = self.text_window(parent,'Agent检测结果','\n'.join([location,'',*health['checks']]))
        if not info['installed'] or info['process'] or info['problem']:
            return
        actions = ttk.Frame(popup,padding=(8,0,8,8))
        actions.pack(side='bottom',fill='x',before=popup.winfo_children()[0])

        def start():
            if parent.running:
                return
            popup.destroy()
            def run():
                options = {'jump_secret': jump_secret} if jump_secret is not None else {}
                started = operate(site,secret,'start',progress=parent.progress,**options)
                return detect(site,site_key,secret,started,include_disk=on_started is not None,progress=parent.progress,**options)
            def done(result):
                if on_started:
                    on_started(result)
                else:
                    self.show_site_detection(parent,site_key,secret,result,jump_secret=jump_secret)
            parent.run(run,done,'正在启动 Agent 服务…',
                       on_error=lambda exc:self.text_window(parent,'启动服务失败 · 状态与日志',str(exc)))
        button(actions,'启动服务',start)

    def archive_protocol(self, files):
        if not files or any(not item.get('archive') for item in files):
            return None
        keys = {DesktopWindows.query_protocol(self, query) for query in archive_queries(files).values()}
        return keys.pop() if len(keys) == 1 else None

    def query_protocol(self, query):
        wire_key = query.get('analysisProtocol')
        if not isinstance(wire_key, str):
            return None
        key = wire_key
        header_id = (query.get('header') or {}).get('id')
        entry = self.workspace.get('protocol', key)
        if entry is None and wire_key == query.get('analysisProtocolSha256'):
            # Some desktop catalog IDs are UUIDs; the Agent accepts SHA-256 IDs.
            for candidate, index in self.workspace.listing('protocol_index'):
                if header_id and index.get('header') != header_id:
                    continue
                record = self.workspace.get('protocol', candidate)
                if record and core.protocol_digest(record['protocol']) == wire_key:
                    if entry is not None:
                        return None
                    key, entry = candidate, record
        if not entry or core.protocol_digest(entry['protocol']) != query.get('analysisProtocolSha256'):
            return None
        if header_id and entry.get('header') != header_id:
            return None
        if not header_id and query.get('format') != 'source' and entry['line'] != query.get('line'):
            return None
        return key

    def suggest_protocol(self, files):
        if self.app.protocol_explicit:
            return
        key = self.archive_protocol(files)
        if key:
            self.app.select_protocol(key)
            self.app.protocol_explicit = False

    def site_form(self, win):
        layout = ttk.Panedwindow(win,orient='horizontal')
        layout.pack(fill='both',expand=True,padx=10,pady=8)
        sidebar = ttk.Frame(layout,padding=(0,0,8,0),width=190)
        tabs = Notebook(layout)
        layout.add(sidebar,weight=0)
        layout.add(tabs,weight=1)
        sidebar_header = ttk.Frame(sidebar)
        sidebar_header.pack(fill='x',pady=(0,6))
        ttk.Button(sidebar_header,text='+',width=3,command=lambda:new_site()).pack(side='right')
        site_list = tk.Listbox(sidebar,width=22,exportselection=False)
        site_list.pack(fill='both',expand=True)
        local = ttk.Frame(tabs, padding=12)
        footer = ttk.Frame(local)
        footer.pack(side='bottom',fill='x',pady=(14,0))
        form_canvas = tk.Canvas(local, highlightthickness=0,
                                background=ttk.Style(local).lookup('TFrame','background'))
        form_scrollbar = ttk.Scrollbar(local, orient='vertical', command=form_canvas.yview)
        form_scrollbar.pack(side='right',fill='y')
        form_canvas.configure(yscrollcommand=form_scrollbar.set)
        form_canvas.pack(fill='both',expand=True)
        form = ttk.Frame(form_canvas)
        form_window = form_canvas.create_window(0,0,window=form,anchor='nw')
        form.bind('<Configure>',lambda _event:form_canvas.configure(scrollregion=form_canvas.bbox(form_window)))
        form_canvas.bind('<Configure>',lambda event:form_canvas.itemconfigure(form_window,width=event.width))

        def scroll_form(event):
            widget = event.widget
            while widget is not None and widget is not form_canvas:
                widget = widget.master
            if widget is form_canvas and event.delta:
                steps = max(1, abs(event.delta) // 120)
                form_canvas.yview_scroll(-steps if event.delta > 0 else steps,'units')
                return 'break'

        win.bind('<MouseWheel>',scroll_form,add='+')
        remote = ttk.Frame(tabs, padding=12)
        remote_footer=ttk.Frame(remote)
        remote_footer.pack(side='bottom',fill='x',pady=(14,0))
        tabs.add(local, text='部署信息')
        tabs.add(remote, text='属性')
        fields = [('id','Agent标识',''),('name','Agent名称',''),('host','IP 地址',''),
                  ('ssh_port','SSH 端口','22'),('user','SSH 用户名',''),
                  ('directory','部署目录','/data/tools/raw-data-agent'),('agent_port','通讯端口','8099')]
        options = {}
        draft = {'key':None,'previous':''}
        baseline = {}
        action_buttons = {}
        editable = ('name','ssh_port','agent_port')
        current = tk.StringVar()
        def choose_site(_event):
            selected = site_list.curselection()
            if not selected:
                return
            label=site_list.get(selected[0])
            if label==current.get():
                return
            if win.running:
                site_list.selection_clear(0,'end')
                if current.get() in options:
                    site_list.selection_set(list(options).index(current.get()))
                return
            key=options.get(label,'')
            if draft['key']:
                refresh(key)
            else:
                current.set(label)
                load()
            if tabs.select()==str(remote) and key and self.workspace.get('site',key,{}).get('deployed',True):
                load_selected_config(key)
        site_list.bind('<<ListboxSelect>>',choose_site)
        controls = {}
        values = {'id':tk.StringVar()}
        sections = {}
        for title in ('Agent名称','服务器信息','部署信息'):
            section = ttk.Frame(form,padding=10) if title=='Agent名称' else ttk.LabelFrame(form,text=title,padding=10)
            section.pack(fill='x',pady=(0,8))
            section.columnconfigure(1,weight=1)
            sections[title] = section
        for key,label,default in fields:
            if key=='id':
                continue
            title = 'Agent名称' if key=='name' else '服务器信息' if key in ('host','user','ssh_port') else '部署信息'
            row = len([child for child in sections[title].winfo_children() if isinstance(child,ttk.Entry)])
            controls[key] = field(sections[title],row,label,default)
            values[key] = controls[key][0]

        def refresh(key='',new_draft=False):
            if not new_draft: draft['key']=None
            options.clear()
            options.update({site['name']:code for code,site in self.workspace.listing('site')})
            if new_draft:
                options['新建Agent']=draft['key']
            site_list.delete(0,'end')
            for label in options:
                site_list.insert('end',label)
            current.set(next((label for label,code in options.items() if code == key),''))
            if current.get():
                index=list(options).index(current.get())
                site_list.selection_set(index)
                site_list.activate(index)
                site_list.see(index)
            load()

        def load(_event=None):
            key = options.get(current.get(),'')
            site = self.workspace.get('site', key, {})
            for item, _, default in fields:
                values[item].set((key or uuid.uuid4().hex) if item == 'id' else site.get(item,default))
            remote_view.clear()
            config_state.update(key=key,loading=False,error=None)
            save_config_button.state(['disabled'])
            password.set('')
            jump_password.set('')
            jump = site.get('jump', {})
            use_jump.set(bool(jump))
            for item, (var, _) in jump_controls.items():
                var.set(jump.get(item, '22' if item == 'ssh_port' else ''))
            legacy_http = site.get('mode')=='http'
            deployed = bool(site) and site.get('deployed',True)
            disk_button.state(['!disabled'] if deployed else ['disabled'])
            for item, (_, entry) in controls.items():
                entry.state(['disabled'] if legacy_http or (deployed and item not in editable) else ['!disabled'])
            password_field.state(['disabled'] if legacy_http else ['!disabled'])
            baseline.clear()
            baseline.update({item:values[item].get() for item in values})
            baseline['jump'] = form_jump()
            form_canvas.yview_moveto(0)
            update_actions()
            populate_settings(site.get('settings',{}))
            precheck_status.set('')
            win.status.set('已有 HTTP 直连记录可在数据下载中使用。新Agent通过 SSH 创建。' if legacy_http else '')

        def load_selected_config(key):
            if key!=options.get(current.get(),'') or not win.winfo_exists() or not self.workspace.get('site',key,{}).get('deployed',True):
                return
            if win.running:
                win.after(100,lambda:load_selected_config(key))
                return
            config_state.update(key=key,loading=True,error=None)
            save_config_button.state(['disabled'])
            win.status.set('正在自动加载 Agent 配置…')
            def loaded(view):
                if key==options.get(current.get(),''):
                    config_state.update(key=key,loading=False,error=None)
                    show(view)
                    save_config_button.state(['!disabled'])
            def failed(exc):
                if key==options.get(current.get(),''):
                    config_state.update(key=key,loading=False,error=str(exc))
                    save_config_button.state(['disabled'])
                    win.status.set(f'Agent 配置自动加载失败：{exc}；切换到 Agent 配置页可重试。')
            request('/api/system/config',None,loaded,failed)

        def update_actions(*_args):
            if not action_buttons:
                return
            existing = self.workspace.get('site',options.get(current.get(),''),{})
            deployed=bool(existing) and existing.get('deployed',True)
            active=bool(existing) or bool(draft['key'])
            changed = active and (bool(draft['key']) or bool(password.get())
                                  or (use_jump.get() and bool(jump_password.get()))
                                  or form_jump()!=baseline.get('jump')
                                  or any(values[item].get()!=baseline.get(item) for item in values))
            for label,enabled in (('保存',changed or (active and not deployed)),('取消',changed),('删除',active),('测试',active)):
                action_buttons[label].state(['!disabled'] if enabled and not win.running else ['disabled'])
            site_list.configure(state='disabled' if win.running else 'normal')
            for item,(_,entry) in controls.items():
                entry.state(['disabled'] if win.running or not active or existing.get('mode')=='http' or (deployed and item not in editable) else ['!disabled'])
            disabled = win.running or not active or existing.get('mode')=='http'
            field_state = ['disabled'] if disabled else ['!disabled']
            password_field.state(field_state)
            jump_switch.state(field_state)
            if use_jump.get():
                jump_fields.grid()
            else:
                jump_fields.grid_remove()
            for _, entry in jump_controls.values():
                entry.state(field_state)
            jump_password_field.state(field_state)

        def save_connection():
            if win.running:
                return
            try:
                key,site,secret,jump_secret = connection_inputs(register=True)
                existing=self.workspace.get('site',key)
                if not existing or not existing.get('deployed',True):
                    register_connection()
                    return
                site['deployed']=True
                self.workspace.check_site_duplicates(key,site)
                save_secret=bool(password.get())
                save_jump_secret=bool(jump_password.get()) and jump_secret is not None
                old_jump = (existing.get('jump') or {}).get('credential_key')
                options = {'jump_secret': jump_secret} if jump_secret is not None else {}
                route_changed = site.get('jump') != existing.get('jump')
                port_changed = site['agent_port'] != existing.get('agent_port')

                def save_credentials():
                    if save_jump_secret:
                        windows_credentials.save(site['jump']['credential_key'],jump_secret)
                    if save_secret:
                        windows_credentials.save(key,secret)

                def persist(_result=None):
                    self.workspace.register_site(key,site,replace=True,save_credential=save_credentials)
                    old=self.clients.pop(key,None)
                    if old: old.close()
                    refresh(key)
                    win.status.set('Agent 信息已保存。')
                    if old_jump and old_jump != (site.get('jump') or {}).get('credential_key'):
                        try:
                            windows_credentials.delete(old_jump)
                        except OSError as exc:
                            win.status.set(f'Agent 信息已保存，旧跳板机凭据清理失败：{exc}')

                if route_changed or port_changed or save_jump_secret:
                    def verify_and_apply():
                        if route_changed or save_jump_secret:
                            info = operate(site,secret,'check',progress=win.progress,**options)
                            if info['problem'] or not info['installed']:
                                raise ValueError(info['problem'] or '该连接未找到已登记的 Agent。')
                            if existing.get('instance') and info.get('instance') != existing['instance']:
                                raise ValueError('当前连接对应的 Agent 实例与已登记实例不一致。')
                            if not existing.get('instance') and existing.get('host_key') and info.get('host_key') != existing['host_key']:
                                raise ValueError('当前连接对应的目标服务器主机密钥与已登记记录不一致。')
                        if port_changed:
                            result=operate(site,secret,'configure-port',progress=win.progress,**options)
                            if result.get('deferred'):
                                raise ValueError('仍有任务或下载未结束，本次未修改通讯端口。请稍后重新保存。')
                    win.run(verify_and_apply,persist,'正在验证连接并保存 Agent 信息…',
                            on_error=lambda exc:self.text_window(win,'保存失败',str(exc)))
                else:
                    persist()
            except (OSError,ValueError) as exc:
                self.text_window(win,'保存失败',str(exc))

        def cancel_connection():
            if win.running:
                return
            if draft['key']:
                previous=draft['previous']
                refresh(previous)
                if previous: load_selected_config(previous)
                return
            for item in values:
                values[item].set(baseline.get(item,''))
            password.set('')
            jump_password.set('')
            jump = baseline.get('jump') or {}
            use_jump.set(bool(jump))
            for item, (var, _) in jump_controls.items():
                var.set(jump.get(item, '22' if item == 'ssh_port' else ''))
            update_actions()

        def form_jump():
            if not use_jump.get():
                return None
            return {item: var.get().strip() for item, (var, _) in jump_controls.items()}

        def form_site():
            key = values['id'].get().strip()
            saved = self.workspace.get('site',key,{}) if key==options.get(current.get()) else {}
            site = {key:var.get().strip() for key,var in values.items() if key!='id'}
            site = {**saved, **site, 'mode':saved.get('mode','ssh'), 'target':saved.get('target','127.0.0.1'),
                    'ssh_auth':'密码' if password.get() else saved.get('ssh_auth','密码')}
            site.pop('jump', None)
            jump = form_jump()
            if jump is not None:
                site['jump'] = jump
                if re.fullmatch(r'[0-9]{1,5}', jump['ssh_port']):
                    jump['ssh_port'] = str(int(jump['ssh_port']))
                    jump['credential_key'] = jump_credential_key(key,jump)
            return site

        def new_site():
            if win.running:
                return
            if draft['key']:
                tabs.select(local)
                controls['name'][1].focus_set()
                return
            draft.update(key=uuid.uuid4().hex,previous=options.get(current.get(),''))
            refresh(draft['key'],new_draft=True)
            site_list.focus_set()
            tabs.select(local)
            controls['name'][1].focus_set()
            win.status.set('填写 SSH 参数后可先测试，点击保存自动部署或导入。')

        def connection_inputs(*, register=False):
            key = values['id'].get().strip()
            site = form_site()
            if site['mode']!='ssh':
                raise ValueError('请点击Agent栏的 +，填写 SSH 参数。')
            if register and (not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',key) or not site['name']):
                raise ValueError('请填写 Agent 名称。')
            if register:self.workspace.check_name('site',site['name'],key)
            if register and self.workspace.get('site',key) and key!=options.get(current.get()):
                raise ValueError('该 Agent 已存在，请从左侧选择后编辑。')
            if not all(site.get(field) for field in ('host','user','directory')):
                raise ValueError('请填写服务器地址、SSH 用户名和 Agent 部署目录。')
            for field_key in ('ssh_port','agent_port'):
                if not re.fullmatch(r'[0-9]{1,5}',site[field_key]) or not 1<=int(site[field_key])<=65535:
                    raise ValueError('SSH 和 Agent 通讯端口须为 1～65535 的整数。')
            secret = password.get()
            if not secret:
                if not self.workspace.get('site',key):
                    raise ValueError('请输入服务器密码。')
                secret = windows_credentials.read(key)
            jump_secret = None
            if jump := site.get('jump'):
                if not jump['host'] or not jump['user']:
                    raise ValueError('请填写跳板机地址和 SSH 用户名。')
                if not jump.get('credential_key') or not 1 <= int(jump['ssh_port']) <= 65535:
                    raise ValueError('跳板机 SSH 端口须为 1～65535 的整数。')
                if site['ssh_auth'] != '密码':
                    raise ValueError('请填写目标服务器的 SSH 密码。')
                jump_secret = jump_password.get()
                if not jump_secret:
                    try:
                        jump_secret = windows_credentials.read(jump['credential_key'])
                    except ValueError as exc:
                        raise ValueError('请输入跳板机 SSH 密码。') from exc
            return key,dict(site,ssh_auth='密码'),secret,jump_secret

        def test_connection():
            if win.running:
                return
            try:
                self.workspace.check_site_duplicates(values['id'].get().strip(),form_site())
                key,site,secret,jump_secret = connection_inputs()
            except (OSError,ValueError) as exc:
                win.status.set(str(exc))
                self.text_window(win,'测试未通过',str(exc))
                return
            options = {'jump_secret': jump_secret} if jump_secret is not None else {}
            def check():
                info=operate(site,secret,'check',progress=win.progress,**options)
                self.workspace.check_site_duplicates(key,detected_site(site,info))
                return detect(site,key,secret,info,progress=win.progress,**options)
            win.run(check,
                    lambda health:self.show_site_detection(win,key,secret,health,jump_secret=jump_secret),
                    '正在检测Agent…',on_error=lambda exc:self.text_window(win,'测试失败 · 诊断详情',''.join(traceback.format_exception(type(exc),exc,exc.__traceback__))))

        def register_connection():
            existing=self.workspace.get('site',values['id'].get().strip())
            if existing and existing.get('deployed',True):
                return
            if win.running:
                return
            try:
                key,site,secret,jump_secret = connection_inputs(register=True)
                self.workspace.check_site_duplicates(key,site)
                initial = directory_values()
            except (OSError,ValueError) as exc:
                win.status.set(str(exc))
                return
            connection_options = {'jump_secret': jump_secret} if jump_secret is not None else {}
            bundle = self.workspace.base/'agent-package.zip'

            def save_credentials():
                if jump_secret is not None:
                    windows_credentials.save(site['jump']['credential_key'],jump_secret)
                windows_credentials.save(key,secret)

            def run():
                info = operate(site,secret,'check',progress=win.progress,**connection_options)
                if info['problem']:
                    raise ValueError(info['problem'])
                resolved = detected_site(site,info)
                self.workspace.check_site_duplicates(key,resolved)
                imported = info['installed']
                if not imported:
                    if not bundle.is_file():
                        raise ValueError(f'缺少 Agent 安装包：{bundle}')
                    info = operate(site,secret,'install',bundle,initial=initial,progress=win.progress,**connection_options)
                health = detect(site,key,secret,info,progress=win.progress,**connection_options)
                health['site']['deployed']=True
                self.workspace.register_site(key,health['site'],replace=bool(existing),
                                             save_credential=save_credentials)
                return imported,health

            def done(result):
                imported,health = result
                refresh(key)
                load_selected_config(key)
                win.status.set('已导入现有 Agent 并保存Agent。' if imported else '已部署 Agent 并保存Agent。')
                self.show_site_detection(win,key,secret,health)
            win.run(run,done,'正在检查部署目录并部署/导入…')

        password=tk.StringVar()
        server = sections['服务器信息']
        ttk.Label(server,text='SSH 密码').grid(row=3,column=0,sticky='w',padx=(0,8),pady=4)
        password_field = ttk.Entry(server,textvariable=password,show='*')
        password_field.grid(row=3,column=1,sticky='ew',pady=4)
        use_jump = tk.BooleanVar()
        jump_switch = ttk.Checkbutton(server,text='通过跳板机连接',variable=use_jump)
        jump_switch.grid(row=4,column=0,columnspan=2,sticky='w',pady=(6,2))
        jump_fields = ttk.Frame(server)
        jump_fields.grid(row=5,column=0,columnspan=2,sticky='ew')
        jump_fields.columnconfigure(1,weight=1)
        jump_controls = {
            'host': field(jump_fields,0,'跳板机地址'),
            'ssh_port': field(jump_fields,1,'跳板机 SSH 端口','22'),
            'user': field(jump_fields,2,'跳板机 SSH 用户名'),
        }
        jump_password = tk.StringVar()
        ttk.Label(jump_fields,text='跳板机 SSH 密码').grid(row=3,column=0,sticky='w',padx=(0,8),pady=4)
        jump_password_field = ttk.Entry(jump_fields,textvariable=jump_password,show='*')
        jump_password_field.grid(row=3,column=1,sticky='ew',pady=4)

        def lifecycle(action,targets=None):
            key=values['id'].get().strip()
            site=form_site()
            existing=self.workspace.get('site',key)
            if win.running:
                return
            if site['mode']!='ssh':
                win.status.set('远程部署、检测和卸载需要使用 SSH 连接方式。')
                return
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',key) or not all(site.get(k) for k in ('name','host','user','directory')):
                win.status.set('请填写 Agent 名称、服务器、SSH 用户及部署目录')
                return
            if existing and key!=options.get(current.get()):
                win.status.set('请先选择原已登记 Agent')
                return
            endpoint_fields = ('host','user','directory','ssh_port','jump')
            if action in ('preview','uninstall','abort','finish') and (not existing or any(existing.get(k)!=site.get(k) for k in endpoint_fields) or (use_jump.get() and jump_password.get())):
                win.status.set('完全卸载前请保存并核对当前服务器、连接方式和部署目录')
                return
            secret=password.get()
            try:
                if secret: windows_credentials.save(key,secret)
                else: secret=windows_credentials.read(key)
            except (ValueError,OSError) as exc:
                win.status.set(str(exc))
                return
            operation = self.workspace.get('uninstall',key)
            if action == 'preview' and operation is None:
                operation = {'id':uuid.uuid4().hex,'site':site}
                self.workspace.put('uninstall',key,operation)
            if action in ('preview','uninstall','abort','finish'):
                if not operation or any(operation['site'].get(k)!=site.get(k) for k in endpoint_fields):
                    win.status.set('请切换回卸载记录对应的服务器和部署目录')
                    return
                targets = operation['id']
            def run():
                return operate(site,secret,action,targets=targets,progress=win.progress)
            def done(result):
                if action in ('preview','uninstall'):
                    if key!=values['id'].get().strip() or site!=form_site():
                        win.status.set('Agent已切换，请切回原Agent继续卸载')
                        return
                    phase=result['phase']
                    if phase=='done':
                        operation['report']=result
                        self.workspace.put('uninstall',key,operation)
                        lifecycle('finish')
                        return
                    if phase in ('stopping','deleting'):
                        lifecycle('uninstall')
                        return
                    if phase=='drain':
                        live=result['live']
                        win.status.set(f"排空中 · 在途任务 {live['busyTasks']} · 下载 {live['downloads']}。排空后再次点击「卸载」")
                        return
                    live=result.get('live') or {}
                    targets_text='\n'.join(result['entries'])
                    retained='\n'.join(result['retained'])
                    summary=f"{site['host']} · {site['directory']}\n任务 {live.get('tasks','未核验')} · 结果包 {live.get('results','未核验')} · 删除文件 {size(result['bytes'])}\n"
                    if messagebox.askyesno('确认永久删除',summary+'\n删除范围\n'+targets_text+'\n保留项\n'+retained,parent=win):
                        operation['confirmed']=result
                        self.workspace.put('uninstall',key,operation)
                        lifecycle('uninstall')
                    else:
                        lifecycle('abort')
                    return
                if action=='abort':
                    self.workspace.delete('uninstall',key)
                    win.status.set('已退出删除确认，Agent 恢复接收操作')
                    return
                if action=='finish':
                    report=operation['report']
                    self.workspace.put('uninstall_history',operation['id'],report)
                    self.workspace.delete('uninstall',key)
                    unregister(key)
                    win.status.set('服务器卸载完成')
                    self.text_window(win,'卸载结果','已处理\n'+'\n'.join(report['entries'])+'\n\n保留\n'+'\n'.join(report['retained']))
                    return
            win.run(run,done,'正在操作服务器…')

        def unregister(key):
            jump = self.workspace.get('site',key,{}).get('jump')
            self.workspace.delete('site',key)
            if self.site_key()==key: self.workspace.put('settings','last_site','')
            old=self.clients.pop(key,None)
            if old: old.close()
            refresh()
            for credential_key in (key, jump['credential_key'] if jump else None):
                if credential_key:
                    try:
                        windows_credentials.delete(credential_key)
                    except OSError as exc:
                        win.status.set(str(exc))

        def remove():
            if win.running:
                return
            key=options.get(current.get())
            if not key: return
            if draft['key']:
                cancel_connection()
                return
            if not self.workspace.get('site',key,{}).get('deployed',True):
                unregister(key)
                return
            operation=self.workspace.get('uninstall',key)
            if operation:
                lifecycle('finish' if operation.get('report') else 'preview')
                return
            dialog=tk.Toplevel(win)
            dialog.title('卸载 Agent')
            dialog.transient(win)
            dialog.grab_set()
            ttk.Label(dialog,text='取消本机注册：'+current.get(),padding=10).pack()
            full=tk.BooleanVar(value=False)
            ttk.Checkbutton(dialog,text='完全卸载服务器服务、程序及数据',variable=full).pack(padx=10)
            def confirm():
                complete=full.get()
                dialog.destroy()
                if complete: lifecycle('preview')
                else: unregister(key)
            ttk.Button(dialog,text='确认',command=confirm).pack(pady=8)
        actions=footer
        action_buttons['删除']=ttk.Button(sidebar_header,text='−',width=3,command=remove)
        action_buttons['删除'].pack(side='right',padx=(0,6))
        for label,callback in (('测试',test_connection),):
            action_buttons[label]=ttk.Button(actions,text=label,command=callback)
            action_buttons[label].pack(side='left',padx=3,pady=3)
        for label,callback in (('取消',cancel_connection),('保存',save_connection)):
            action_buttons[label]=ttk.Button(footer,text=label,command=callback)
            action_buttons[label].pack(side='right',padx=3,pady=3)
        for item in values:
            values[item].trace_add('write',update_actions)
        password.trace_add('write',update_actions)
        use_jump.trace_add('write',update_actions)
        jump_password.trace_add('write',update_actions)
        for var, _ in jump_controls.values():
            var.trace_add('write',update_actions)
        win.status.trace_add('write',update_actions)

        remote_view = {}
        config_state = {'key':None,'loading':False,'error':None}
        defaults = {'hdfs.browse.root':'/user/bytedatabackup',
                    'jobs.directory':'/data/tools/raw-data-agent/jobs',
                    'retention.days':'7','retention.bytes':'100000000000','limits.free.bytes':'10000000000',
                    'disk.warn.free.percent':'10','disk.warn.free.bytes':'0'}
        gb = Decimal(1_000_000_000)
        percent_key = 'disk.warn.free.percent'
        capacity_key = 'disk.warn.free.bytes'
        settings = {}
        precheck_status = tk.StringVar()
        precheck_result = {}

        def group(title):
            section = ttk.LabelFrame(remote,text=title,padding=(10,6))
            section.pack(fill='x',pady=(0,9))
            section.columnconfigure(0,weight=1,uniform='settings')
            section.columnconfigure(1,weight=1,uniform='settings')
            return section

        def setting(parent, key, label, column=0, span=1):
            box = ttk.Frame(parent)
            box.grid(row=0,column=column,columnspan=span,sticky='ew',padx=(0,8))
            ttk.Label(box,text=label).pack(anchor='w')
            settings[key] = tk.StringVar()
            ttk.Entry(box,textvariable=settings[key]).pack(side='left',fill='x',expand=True)
            return box

        retention = group('拉取数据保留')
        setting(retention,'retention.days','时长（天）')
        setting(retention,'retention.bytes','容量（GB）',1)
        disk = group('磁盘保护')
        setting(disk,'limits.free.bytes','最低可用空间（GB）')
        alarm = ttk.Frame(disk)
        alarm.grid(row=0,column=1,sticky='ew')
        ttk.Label(alarm,text='剩余磁盘告警（0 关闭）').pack(anchor='w')
        alarm_unit = ttk.Combobox(alarm,values=('百分比 %','容量 GB','双阈值'),state='readonly',width=9)
        alarm_unit.pack(side='left',padx=(0,6))
        alarm_inputs = ttk.Frame(alarm)
        alarm_inputs.pack(side='left',fill='x',expand=True)
        settings[percent_key] = tk.StringVar()
        settings[capacity_key] = tk.StringVar()
        alarm_entries = {}
        for key, unit in ((percent_key, '%'), (capacity_key, 'GB')):
            box = ttk.Frame(alarm_inputs)
            ttk.Entry(box,textvariable=settings[key],width=7).pack(side='left',fill='x',expand=True)
            ttk.Label(box,text=unit).pack(side='left',padx=(2,0))
            alarm_entries[key] = box

        def show_alarm(_event=None):
            mode = alarm_unit.get()
            for key, unit in ((percent_key,'百分比 %'),(capacity_key,'容量 GB')):
                entry = alarm_entries[key]
                entry.pack_forget()
                if mode in (unit,'双阈值'):
                    entry.pack(side='left',fill='x',expand=True,padx=(0,4))

        alarm_unit.bind('<<ComboboxSelected>>',show_alarm)
        export = group('导出结果目录')
        path_box = setting(export,'jobs.directory','服务器绝对路径',span=2)
        ttk.Button(path_box,text='预检查',command=lambda:precheck()).pack(side='left',padx=(8,0))
        ttk.Label(export,textvariable=precheck_status,wraplength=640).grid(
            row=1,column=0,columnspan=2,sticky='w',pady=(5,0))
        settings['jobs.directory'].trace_add('write',lambda *_:(precheck_status.set(''),precheck_result.clear()))
        settings['limits.free.bytes'].trace_add('write',lambda *_:(precheck_status.set(''),precheck_result.clear()))
        setting(group('HDFS 目录'),'hdfs.browse.root','HDFS 浏览根目录',span=2)

        def populate_settings(values):
            merged = {**defaults, **values}
            for key,var in settings.items():
                value = merged[key]
                if key in ('retention.bytes','limits.free.bytes',capacity_key):
                    value = format((Decimal(value)/gb).normalize(),'f')
                var.set(value)
            percent = int(merged[percent_key])
            capacity = int(merged[capacity_key])
            alarm_unit.set('双阈值' if percent and capacity else '容量 GB' if capacity else '百分比 %')
            show_alarm()

        def request(path, payload, on_done, on_error=None):
            try:
                agent = self.client(options.get(current.get(),''))
                self.admin_request(win,agent,lambda:agent.api(path,payload),on_done,on_error=on_error)
            except ValueError as exc:
                win.status.set(str(exc))
                if on_error:
                    on_error(exc)

        def show(view):
            remote_view.clear()
            remote_view.update(view)
            populate_settings(view['values'])
            win.status.set(f'生效结果目录：{view["activeJobs"]}' + (' · 待重启' if view['pendingRestart'] else ''))

        def bytes_from_gb(key, label, minimum=0):
            try:
                count = Decimal(settings[key].get().strip()) * gb
                if count.is_finite() and minimum<=count<=2**63-1 and count==count.to_integral_value():
                    return str(int(count))
            except InvalidOperation:
                pass
            raise ValueError(f'{label}请输入有效的 GB 数值。')

        def directory_values():
            values = {key:var.get().strip() for key,var in settings.items()}
            values['retention.bytes'] = bytes_from_gb('retention.bytes','结果保留容量',1)
            values['limits.free.bytes'] = bytes_from_gb('limits.free.bytes','最低可用空间')
            mode = alarm_unit.get()
            values[percent_key] = values[percent_key] if mode in ('百分比 %','双阈值') else '0'
            if not re.fullmatch(r'[0-9]{1,3}',values[percent_key]) or int(values[percent_key])>100:
                raise ValueError('磁盘告警百分比须为 0～100 的整数。')
            values[capacity_key] = bytes_from_gb(capacity_key,'磁盘告警容量') if mode in ('容量 GB','双阈值') else '0'
            if not re.fullmatch(r'[0-9]{1,10}',values['retention.days']) or not 0<int(values['retention.days'])<=2**31-1:
                raise ValueError('结果保留天数须为正整数。')
            return values

        def precheck():
            if win.running:
                return
            selected_key = options.get(current.get(),'')
            path = settings['jobs.directory'].get().strip()
            free = settings['limits.free.bytes'].get().strip()
            try:
                minimum = bytes_from_gb('limits.free.bytes','最低可用空间')
                if not path.startswith('/'):
                    raise ValueError('请输入服务器绝对路径。')
            except ValueError as exc:
                precheck_status.set(str(exc))
                return

            def current_input():
                return (selected_key==options.get(current.get(),'') and path==settings['jobs.directory'].get().strip()
                        and free==settings['limits.free.bytes'].get().strip())

            def failed(exc):
                if current_input():
                    precheck_status.set(f'预检查失败：{exc}')

            def done(result):
                if not current_input():
                    return
                precheck_result.clear()
                if result['ready']:
                    precheck_result.update(site=selected_key,path=path,minimum=minimum,revision=remote_view.get('revision'))
                gib = 1024**3
                available = result['targetUsableBytes']/gib
                reserve = result['minimumBytes']/gib
                if not result['ready']:
                    precheck_status.set(f'预检查未通过。目标可用 {available:.2f} GiB，迁移后余量不足 {reserve:.2f} GiB。')
                elif result['migrationRequired']:
                    move = result['sourceBytes']/gib
                    left = result['remainingBytes']/gib
                    precheck_status.set(f'预检查通过。目标可用 {available:.2f} GiB，需迁移 {move:.2f} GiB，迁移后余量 {left:.2f} GiB。')
                else:
                    precheck_status.set(f'预检查通过。目标可用 {available:.2f} GiB，安全余量 {reserve:.2f} GiB。')

            precheck_status.set('正在预检查…')
            if selected_key:
                request('/api/system/config/check-directory',{'path':path,'minimumBytes':minimum},done,failed)
            else:
                try:
                    _,site,secret = connection_inputs()
                except (OSError,ValueError) as exc:
                    failed(exc)
                    return
                def progress(message):
                    def display(_):
                        if current_input():
                            precheck_status.set(message)
                            win.status.set(message)
                    win.jobs.put((display,None))
                win.run(lambda:operate(site,secret,'precheck',initial={'path':path,'minimumBytes':minimum},progress=progress),
                        done,'正在检查新Agent结果目录…',on_error=failed)

        def save_remote():
            if win.running:
                return
            if not remote_view or config_state['key']!=options.get(current.get(),''):
                key=options.get(current.get(),'')
                if key: load_selected_config(key)
                else: win.status.set('请先保存 Agent 信息，再保存配置。')
                return
            try:
                values = directory_values()
            except ValueError as exc:
                win.status.set(str(exc))
                return
            if values['jobs.directory'] != remote_view['values']['jobs.directory']:
                expected = dict(site=options.get(current.get(),''),path=values['jobs.directory'],
                                minimum=values['limits.free.bytes'],revision=remote_view.get('revision'))
                if precheck_result != expected:
                    win.status.set('结果目录已修改，请先通过预检查。')
                    return
            key=options.get(current.get(),'')
            def saved(view):
                if key!=options.get(current.get(),''):
                    return
                show(view)
                try:
                    site=self.workspace.get('site',key)
                    secret=windows_credentials.read(key)
                except (OSError,ValueError) as exc:
                    win.status.set(f'配置已保存，重启失败：{exc}')
                    return
                def restarted(result):
                    if result['deferred']:
                        messagebox.showinfo('稍后重启','配置已保存。仍有任务或下载未结束，请结束后重新保存配置以重启。',parent=win)
                    else:
                        win.status.set('配置已保存，Agent 已重启。')
                win.run(lambda:operate(site,secret,'restart',progress=win.progress),restarted,'配置已保存，正在检查任务并重启…')
            request('/api/system/config', {**remote_view,'values':values}, saved)

        actions = remote_footer
        disk_button = ttk.Button(actions, text='Agent 磁盘管理',
                                 command=lambda: self.agent_disks(options.get(current.get(), '')))
        disk_button.pack(side='left')
        save_config_button=ttk.Button(actions,text='保存配置',command=save_remote,state='disabled')
        save_config_button.pack(side='right')
        def tab_changed(_event=None):
            key=options.get(current.get(),'')
            if tabs.select()==str(remote) and key and self.workspace.get('site',key) and self.workspace.get('site',key).get('deployed',True) and not remote_view and not config_state['loading']:
                load_selected_config(key)
        tabs.bind('<<NotebookTabChanged>>',tab_changed)
        refresh(self.site_key())

    def admin_request(self, win, agent, action, done, on_error=None):
        def request():
            try:
                return action()
            except Exception as exc:
                if getattr(exc,'status',None)!=403 or agent.site.get('mode')!='ssh':
                    raise
                # Existing Agents keep their token protocol. Authenticate through
                # the already authorized SSH account without a second user prompt.
                secret=agent.ssh_secret if agent.ssh_secret is not None else windows_credentials.read(agent.key)
                result=operate(agent.site,secret,'credentials',progress=win.progress)
                agent.api('/api/system/login',{'token':result['token']})
                return action()
        def failed(exc):
            if on_error:
                on_error(exc)
            else:
                self.text_window(win,'Agent 操作失败',str(exc))
        win.run(request,done,on_error=failed)

    def line_form(self, win):
        win.minsize(900, 560)
        local = ttk.Frame(win, padding=10)
        local.pack(fill='both', expand=True)
        fields = ttk.Frame(local)
        fields.pack(fill='x')
        name_field = ttk.Frame(fields)
        city_field = ttk.Frame(fields)
        name_field.grid(row=0, column=0, sticky='ew', padx=(0, 16))
        city_field.grid(row=0, column=1, sticky='ew')
        fields.columnconfigure((0, 1), weight=1, uniform='line_fields')
        for cell in (name_field, city_field):
            cell.columnconfigure(1, weight=1)
        name, name_entry = field(name_field, 0, '线路名称')
        city, city_entry = field(city_field, 0, '城市')
        actions = ttk.Frame(local)
        actions.pack(fill='x', pady=(4, 8))
        actions.columnconfigure(2, weight=1)
        style = ttk.Style(win)
        win.line_symbol_font = font.Font(root=win, font=style.lookup('TButton', 'font') or 'TkDefaultFont')
        win.line_symbol_font.configure(size=round(win.line_symbol_font.cget('size') * 1.35))
        style.configure('LineSymbol.TButton', font=win.line_symbol_font)
        tree = self.app.tree(local,[('name','名称',260),('city','城市',120),('versions','分析协议',110)])
        state_local = dict(key=None,draft=None,previous=None,loading=False,baseline=None)
        controls = {}
        def update_local(*args):
            if state_local['loading'] or not controls:return
            dirty=bool(state_local['draft']) or (bool(state_local['key']) and tuple(v.get() for v in (name,city))!=state_local['baseline'])
            for label,enabled in (('保存线路',dirty),('删除',bool(state_local['key']))):
                controls[label].state(['!disabled'] if enabled else ['disabled'])
        def fill_local(key):
            state_local['loading']=True
            state_local['key']=key
            item=self.workspace.get('line',key,{})
            for var,value in ((name,item.get('name','')),(city,item.get('city',''))):var.set(value)
            for widget in (name_entry, city_entry):
                widget.configure(state='normal' if key else 'disabled')
            state_local['baseline']=tuple(v.get() for v in (name,city))
            state_local['loading']=False
            update_local()
        def refresh(select=None):
            state_local['loading']=True
            versions = self.workspace.listing('protocol_index')
            tree.delete(*tree.get_children())
            for key,item in self.workspace.listing('line'):
                count = sum(entry['line'] == key for _, entry in versions)
                tree.insert('','end',iid=key,values=(item['name'],item['city'],count))
            if state_local['draft']:tree.insert('','end',iid=state_local['draft'],values=('新建线路','',''))
            if select and tree.exists(select):tree.selection_set(select);tree.focus(select);tree.see(select)
            state_local['loading']=False
        def choose(_event=None):
            if state_local['loading']:return
            lid = selected(tree)
            if not lid or lid==state_local['key']:return
            if state_local['draft']:
                state_local['draft']=None
                refresh(lid)
            fill_local(lid)
        def create():
            if state_local['draft']:return
            state_local['previous']=state_local['key']
            state_local['draft']='draft-'+uuid.uuid4().hex
            refresh(state_local['draft']);fill_local(state_local['draft']);name_entry.focus_set()
        def cancel_local():
            key=state_local['key']
            if state_local['draft']:
                key=state_local['previous'];state_local['draft']=None
                refresh(key)
            fill_local(key)
        def save():
            try:
                lid=self.workspace.save_line(name.get(),city.get(),None if state_local['draft'] else state_local['key'])
            except ValueError as exc:
                messagebox.showinfo('无法保存线路',str(exc),parent=win);return
            state_local['draft']=None
            refresh(lid);fill_local(lid)
        def remove():
            key=state_local['key']
            if not key:return
            if state_local['draft']:cancel_local();return
            item=self.workspace.get('line',key)
            if not messagebox.askyesno('删除线路',f'删除桌面线路「{item["name"]}」？此操作不修改 Agent 上的线路配置。',parent=win):return
            try:self.workspace.delete_line(key)
            except ValueError as exc:
                messagebox.showinfo('无法删除线路',str(exc),parent=win);return
            records=self.workspace.listing('line');next_key=records[0][0] if records else None
            refresh(next_key);fill_local(next_key)
        tree.bind('<<TreeviewSelect>>',choose)
        ttk.Button(actions, text='+', width=3, style='LineSymbol.TButton', command=create).grid(
            row=0, column=0, sticky='ns', padx=(0, 6))
        controls['删除'] = ttk.Button(actions, text='−', width=3, style='LineSymbol.TButton', command=remove)
        controls['删除'].grid(row=0, column=1, sticky='ns')
        controls['保存线路'] = ttk.Button(actions, text='保存线路', command=save)
        controls['保存线路'].grid(row=0, column=3, sticky='ns')
        bind_action(win, '<Escape>', cancel_local)
        for var in (name,city):var.trace_add('write',update_local)
        records=self.workspace.listing('line');first_key=records[0][0] if records else None
        refresh(first_key);fill_local(first_key)

    def result_form(self, win, remote, site_key):
        overview = ttk.Label(remote, style='Note.TLabel', padding=(4, 4))
        overview.pack(fill='x')
        row = ttk.Frame(remote)
        row.pack(fill='x')
        tree = self.app.tree(remote, [('name','结果',235),('line','线路 / 标识',150),('bytes','大小',100),
                                     ('finished','完成时间（UTC+08:00）',178),('locked','占用',75),('file','文件',180)])
        view = {}
        inventory = {}
        endpoint = '/api/system/results'
        cleanup = '/api/system/tasks/older-than-30-days'

        def update_actions(_event=None):
            result = inventory.get(selected(tree))
            delete_button.state(['!disabled'] if result and not result['locked'] and not win.running else ['disabled'])

        def show(data):
            current = selected(tree)
            view.update(data)
            inventory.clear()
            tree.delete(*tree.get_children())
            for item in data['items']:
                inventory[item['id']] = item
                line_id = item['line']
                line = (self.workspace.get('line', line_id, {}).get('name')
                        or self.workspace.get('header', line_id, {}).get('name') or line_id or '—')
                tree.insert('', 'end', iid=item['id'], values=(item['name'], line, size(item['bytes']),
                            task_display_time(item['finished']), '使用中' if item['locked'] else '', item['file']))
            disk = data['disk']
            overview.configure(text=f'{len(inventory)} 个 ZIP · 合计 {size(data["bytes"])} · 可用 {size(disk["usable"])}'
                                    f' · 自动保留 {data["retentionDays"]} 天 / {size(data.get("retentionBytes"))}')
            win.status.set(data['directory'] + (f' · {disk["warning"]}' if disk.get('warning') else ''))
            if current and tree.exists(current):
                tree.selection_set(current)
            update_actions()

        def run(action):
            if win.running:
                return
            try:
                agent = self.client(site_key)
            except ValueError as exc:
                win.status.set(str(exc))
                return

            def request_admin(action, done):
                def failed(error):
                    update_actions()
                    if getattr(error, 'status', None) == 403 and agent.site.get('mode') == 'http':
                        token = simpledialog.askstring('Agent 管理认证', '请输入当前 Agent 的管理口令。',
                                                       show='*', parent=win)
                        if token:
                            def login_and_run():
                                agent.api('/api/system/login', {'token': token})
                                return action()
                            win.run(login_and_run, done, '正在验证管理口令…',
                                    on_error=show_failure)
                        return
                    self.text_window(win, 'Agent 操作失败', str(error))

                def show_failure(error):
                    update_actions()
                    self.text_window(win, 'Agent 操作失败', str(error))

                self.admin_request(win, agent, action, done, on_error=failed)

            def refresh():
                request_admin(lambda: agent.api(endpoint), show)
                update_actions()

            def preview(data):
                eligible = data['eligible']
                summary = f'可清理 {eligible} 条任务记录，另有 {data["inUse"]} 条正在使用。'
                summary += '\n将同时删除这些任务的导出结果。'
                if not eligible:
                    messagebox.showinfo('30 天前任务', summary, parent=win)
                elif messagebox.askyesno('清理 30 天前任务', summary, parent=win):
                    request_admin(
                        lambda: agent.api(cleanup, {'confirmation':'delete-old-tasks'}), cleaned)

            def cleaned(data):
                summary = f'已删除 {data["removed"]} 条任务，跳过 {data["inUse"]} 条正在使用的任务。'
                if data.get('failures'):
                    summary += '\n清理失败的任务：\n' + '\n'.join(data['failures'])
                messagebox.showinfo('清理结果', summary, parent=win)
                refresh()

            if action == 'list':
                refresh()
            elif action == 'clean':
                request_admin(lambda: agent.api(cleanup), preview)
            else:
                key = selected(tree)
                result = inventory.get(key)
                if not result or result['locked']:
                    return
                if messagebox.askyesno('仅删除所选 ZIP',
                        f'{view["directory"]}\n{result["file"]}\n\n任务记录会保留。', parent=win):
                    request_admin(
                        lambda: agent.api(f'{endpoint}/{key}/delete', {'confirmation':'delete-result'}),
                        lambda _data: refresh())

        button(row, '刷新结果', lambda: run('list'))
        delete_button = ttk.Button(row, text='仅删除所选 ZIP', command=lambda: run('delete'), state='disabled')
        delete_button.pack(side='left', padx=(0, 6), pady=4)
        button(row, '清理 30 天前任务…', lambda: run('clean'))
        tree.bind('<<TreeviewSelect>>', update_actions)
        run('list')

    def protocol_catalog(self, parent, *, by_group=False):
        citybar=ttk.Frame(parent,padding=4)
        citybar.pack(fill='x')
        city,city_box=field(citybar,0,'城市分组','全部城市',('全部城市',))
        columns = [('city','城市',85),('line','线路',140),('header','协议头',180),('name','协议组名称' if not by_group else '名称',210),('version','版本',105)]
        if by_group:
            columns.extend([('group','协议 ID',105),('frequency','周期',95),('orders','包序号',135)])
        tree = self.app.tree(parent, columns)
        choices = {}
        def refresh():
            tree.delete(*tree.get_children())
            choices.clear()
            lines = dict(self.workspace.listing('line'))
            cities={entry.get('city') or '未分组' for entry in lines.values()}
            city_box.configure(values=['全部城市',*sorted(cities)])
            for key,item in sorted(self.workspace.listing('protocol_index'),key=lambda pair:(lines.get(pair[1]['line'],{}).get('city',''),pair[1]['line'],pair[1].get('import_date',''))):
                group_city=lines.get(item['line'],{}).get('city') or '未分组'
                if city.get() not in ('全部城市',group_city):
                    continue
                values = (group_city, lines.get(item['line'], {}).get('name', item['line']),
                          self.workspace.get('header', item['header'], {}).get('name', item['header']),
                          item['name'], item['version'])
                if not by_group:
                    choices[key] = (key, None)
                    tree.insert('', 'end', iid=key, values=values)
                    continue
                for index, group in enumerate(item['groups'] or [None]):
                    iid = key + ':' + str(index)
                    choices[iid] = (key, None if group is None else tuple(group[:2]))
                    group_values = ('—','—','—') if group is None else (group[0],core.frequency_label(item, group[1]),','.join(map(str,group[2])))
                    tree.insert('', 'end', iid=iid, values=values + group_values)
        city_box.bind('<<ComboboxSelected>>', lambda _event: refresh())
        return tree, choices, refresh, citybar

    def choose_analysis_protocol(self):
        if self.app.busy:
            return
        width = min(1260, self.app.winfo_screenwidth() - 40)
        height = min(620, self.app.winfo_screenheight() - 80)
        win, created = self.open('选择解析协议', Window, f'{width}x{height}', show_status=False)
        if not created:
            return
        body = ttk.Frame(win, padding=10)
        body.pack(fill='both', expand=True)
        ttk.Label(body, textvariable=self.app.protocol_label, style='Note.TLabel',
                  wraplength=width - 45).pack(anchor='w', pady=(0, 4))
        actions = ttk.Frame(body)
        actions.pack(side='bottom', fill='x', pady=(4, 0))
        tree, choices, refresh, _citybar = self.protocol_catalog(body, by_group=True)
        tree.configure(selectmode='extended')

        def apply():
            rows = [choices[row] for row in tree.selection() if row in choices]
            if win.running or not rows:
                return
            try:
                self.apply_analysis_protocols(rows)
            except ValueError as error:
                messagebox.showwarning('解析协议选择冲突', str(error), parent=win)
                return
            self.analysis_protocol_rows = (self.app.protocol_selection.copy(), set(rows))
            win.close()

        confirm = ttk.Button(actions, text='应用', command=apply, state='disabled')
        confirm.pack(side='right')
        hint = ttk.Label(actions, text='正在读取解析协议库…', style='Note.TLabel')
        hint.pack(side='left')
        def update_selection(_event=None):
            confirm.state(['!disabled'] if tree.selection() and not win.running else ['disabled'])

        def loaded(_result):
            refresh()
            hint.configure(text='按 Ctrl 或 Shift 可选择多个报文组。' if choices else
                           '协议库为空。请先在协议编辑器导入或配置解析协议。')
            selected_protocol = self.app.protocol_selection or {}
            key, group = selected_protocol.get('key'), selected_protocol.get('group')
            remembered = self.analysis_protocol_rows
            if remembered and remembered[0] == selected_protocol:
                current = [row for row, choice in choices.items() if choice in remembered[1]]
            else:
                current = [row for row, (protocol, message_group) in choices.items()
                           if protocol == key and (group is None or message_group == group)]
            if current:
                tree.selection_set(current)
                tree.see(current[0])
            update_selection()

        tree.bind('<<TreeviewSelect>>', update_selection)
        tree.bind('<Double-1>', lambda event: apply() if tree.identify_row(event.y) else None)
        bind_action(tree, '<Return>', apply)
        bind_action(tree, '<KP_Enter>', apply)
        win.bind('<Escape>', lambda _event: win.close())
        win.grab_set()
        win.run(self.workspace.import_bundled, loaded, '正在读取解析协议库…')

    def apply_analysis_protocols(self, rows):
        if len(rows) == 1:
            self.app.select_protocol(*rows[0])
            return
        from protocol_collection import build, ensure_distinguishable

        grouped = {}
        for key, group in rows:
            grouped.setdefault(key, set()).add(group)
        entries = []
        for key, groups in grouped.items():
            protocol = self.workspace.get('protocol', key)['protocol']
            if None not in groups:
                messages = protocol['messages']
                matching = [message for message in messages
                            if (str(message.get('protocol_id', '')), message['frequency']) in groups]
                if len(grouped) == 1 and len(matching) == len(messages):
                    self.app.select_protocol(key)
                    return
                protocol['messages'] = matching
            entries.append(dict(key=key, protocol=protocol))
        if len(entries) > 1:
            ensure_distinguishable(entries)
        # Multiple groups of the same protocol retain their original signal IDs.
        document = entries[0]['protocol'] if len(entries) == 1 else build(entries)
        key = core.protocol_digest(document)
        self.workspace.put('protocol', key, dict(line='multiple', header='multiple', protocol=document))
        self.app.select_protocol(key)

    def protocol_form(self, win):
        tabs = Notebook(win)
        tabs.pack(fill='both',expand=True,padx=10,pady=8)
        catalog = ttk.Frame(tabs,padding=8)
        headers = ttk.Frame(tabs,padding=8)
        tabs.add(catalog,text='线路协议组')
        tabs.add(headers,text='协议头')
        tree, choices, refresh, citybar = self.protocol_catalog(catalog)

        def open_selected():
            choice = choices.get(selected(tree))
            if win.running or not choice:
                return
            key = choice[0]
            data = self.workspace.get('protocol', key)
            if data:
                self.edit_protocol(win, data['line'], data['header'], data['protocol'], refresh, replacing=key)

        def copy_selected():
            choice = choices.get(selected(tree))
            if win.running or not choice:
                return
            data = self.workspace.get('protocol', choice[0])
            if not data:
                return
            from tkinter import simpledialog
            name = simpledialog.askstring('复制协议组', '请输入新协议组名称。', parent=win)
            if name is None:
                return
            try:
                protocol = dict(data['protocol'], name=name.strip())
                key = self.workspace.save_protocol(protocol, data['line'], data['header'], unique_name=True)
            except ValueError as error:
                messagebox.showerror('复制协议组失败', str(error), parent=win)
                return
            refresh()
            row = next((row for row, (candidate, _) in choices.items() if candidate == key), None)
            if row:
                tree.selection_set(row)
                tree.see(row)
            win.status.set(f'已复制为「{protocol["name"]}」。')

        def delete_selected():
            choice = choices.get(selected(tree))
            if win.running or not choice:
                return
            key = choice[0]
            data = self.workspace.get('protocol_index', key)
            if not data:
                return
            label = f'「{data["name"]}」· {data["version"]}'
            if not messagebox.askyesno('删除协议组', f'删除 {label} 及该版本的全部协议？', parent=win):
                return
            try:
                self.workspace.delete_protocol(key)
            except ValueError as error:
                messagebox.showerror('删除协议组失败', str(error), parent=win)
                return
            refresh()
            win.status.set(f'已删除 {label}。')

        def edit(preferred_line=None, preferred_header=None):
            if win.running:
                return
            setup = tk.Toplevel(win)
            setup.title('新增协议组')
            setup.transient(win.winfo_toplevel())
            body = ttk.Frame(setup,padding=12)
            body.pack(fill='both',expand=True)
            lines = dict(self.workspace.listing('line'))
            available = dict(self.workspace.listing('header'))
            header_names = {item['name']:key for key,item in available.items()}
            line_names = {item['name']:key for key,item in lines.items()}
            line, line_box = field(body, 0, '线路', lines.get(preferred_line, {}).get('name', ''), tuple(line_names))
            head, head_box = field(body, 1, '协议头', available.get(preferred_header, {}).get('name', ''), tuple(header_names))
            hint = tk.StringVar()
            ttk.Label(body, textvariable=hint, style='Note.TLabel', wraplength=450).grid(
                row=2, column=0, columnspan=2, sticky='w', pady=(4, 8))

            def selected_header():
                key = header_names.get(head.get())
                return key, available.get(key, {})

            def analysis_ready(header):
                return bool(header.get('format') or (header.get('rule') and header.get('layout')))

            def recommended_header():
                line_name = ''.join(self.workspace.normalized_name(line.get()).split())
                key = ANALYSIS_HEADER_BY_LINE.get(line_name)
                return key if analysis_ready(available.get(key, {})) else None

            def update_actions(_event=None):
                key, header = selected_header()
                ready = analysis_ready(header)
                recommended = recommended_header()
                if recommended and key != recommended:
                    name = available[recommended]['name']
                    recommendation_button.pack(side='left', padx=(6, 4))
                    status = '当前包头缺少完整分析结构。' if key and not ready else ''
                    hint.set(f'{status}本线路有可用于离线分析的「{name}」。')
                else:
                    recommendation_button.pack_forget()
                    if ready:
                        hint.set('可用于离线分析。')
                    elif key:
                        hint.set('需要补齐完整报文结构（载荷起点、包尾和拆包方式）后才能用于分析。'
                                 if header.get('rule') else '缺少包头字段定义，请先配置协议头并核对原始报文。')
                    else:
                        hint.set('请选择协议头。')
                configure_button.state(['!disabled'] if key and not ready and focus_header else ['disabled'])
                next_button.state(['!disabled'] if ready and line.get() in line_names else ['disabled'])

            def use_recommended():
                key = recommended_header()
                if key:
                    head.set(available[key]['name'])
                update_actions()

            def change_line(_event=None):
                if not analysis_ready(selected_header()[1]):
                    use_recommended()
                else:
                    update_actions()

            def next_step():
                lid = line_names.get(line.get())
                hid, header = selected_header()
                if not lid or not analysis_ready(header):
                    return
                protocol = dict(format=header.get('format') or 'custom', name=lines[lid]['name'],
                                version='', timezone='+08:00', messages=[])
                if 'frequency_periods' in header:
                    protocol['frequency_periods'] = header['frequency_periods']
                if protocol['format'] == 'custom':
                    protocol['headerDefinitions'] = [dict(id=hid, rule=header['rule'], layout=header['layout'])]
                setup.destroy()
                self.edit_protocol(win, lid, hid, protocol, refresh)

            def configure_header():
                hid, _header = selected_header()
                lid = line_names.get(line.get())
                setup.destroy()
                tabs.select(headers)

                def resume(key):
                    tabs.select(catalog)
                    edit(preferred_line=lid, preferred_header=key)

                focus_header(hid, resume)

            row = ttk.Frame(body)
            row.grid(row=3, columnspan=2, sticky='ew')
            next_button = ttk.Button(row, text='继续', command=next_step)
            next_button.pack(side='right')
            configure_button = ttk.Button(row, text='配置所选协议头', command=configure_header)
            configure_button.pack(side='left')
            recommendation_button = ttk.Button(row, text='使用推荐包头', command=use_recommended)
            line_box.bind('<<ComboboxSelected>>', change_line)
            head_box.bind('<<ComboboxSelected>>', update_actions)
            change_line()
            setup.grab_set()
        def compare():
            choice = selected(tree)
            if not choice:
                return
            dialog = tk.Toplevel(win)
            dialog.title('协议组对比')
            dialog.transient(win.winfo_toplevel())
            frame = ttk.Frame(dialog,padding=12)
            frame.pack(fill='both',expand=True)
            options = {' · '.join(map(str,tree.item(key,'values')))+' · '+key[:10]:key for key in choices}
            old,_ = field(frame,0,'旧协议组',next((label for label,key in options.items() if key == choice),''),tuple(options),85)
            new,_ = field(frame,1,'新协议组',choices=tuple(options),width=85)
            def run():
                if old.get() == new.get() or not new.get():
                    return
                a,ag = choices[options[old.get()]]
                b,bg = choices[options[new.get()]]
                self.app.show_protocol_comparison(self.workspace.get('protocol',a)['protocol'],
                    self.workspace.get('protocol',b)['protocol'],ag,bg,old.get(),new.get(),dialog)
            actions = ttk.Frame(frame)
            actions.grid(row=2,columnspan=2,sticky='w')
            button(actions,'开始对比',run)
        actions = ttk.Frame(catalog)
        actions.pack(fill='x')
        button(actions, '新增协议组', edit)
        commands = [('编辑协议组', open_selected), ('复制协议组', copy_selected), ('删除协议组', delete_selected)]
        command_buttons = []
        for label, callback in commands:
            widget = ttk.Button(actions, text=label, command=callback, state='disabled')
            widget.pack(side='left', padx=(0, 6), pady=4)
            command_buttons.append(widget)
        button(actions, '刷新', refresh)

        def update_protocol_commands(_event=None):
            state = 'normal' if selected(tree) and not win.running else 'disabled'
            for widget in command_buttons:
                widget.configure(state=state)

        def update_context_commands(menu):
            state = 'normal' if selected(tree) and not win.running else 'disabled'
            for index in range(len(commands)):
                menu.entryconfigure(index, state=state)

        tree.bind('<<TreeviewSelect>>', update_protocol_commands, add='+')
        ttk.Label(actions, text='双击或按 Enter 编辑', style='Note.TLabel').pack(side='left', padx=4)
        tools = ttk.Frame(citybar)
        citybar.columnconfigure(2, weight=1)
        tools.grid(row=0, column=2, sticky='e')
        button(tools, '协议组对比', compare)
        button(tools, '线路配置', self.lines)
        tree_actions(tree, open_selected, commands, update_context_commands)
        focus_header = self.header_form(win,headers)
        def initialize():
            self.workspace.import_bundled()
        def finished(_):
            refresh()
            headers.event_generate('<<RefreshHeaders>>')
        win.run(initialize,finished,'正在核对本地协议库…')

    def edit_protocol(self, parent, line, header, protocol, refresh, *, replacing=None):
        definition = self.workspace.get('header', header)
        format_id = definition.get('format') or 'custom'
        key = replacing

        def store(doc):
            nonlocal key
            if not doc.get('name','').strip() or not doc.get('version','').strip():
                raise ValueError('请输入协议组名称和版本')
            if doc['format'] != format_id:
                raise ValueError('协议内容的解析格式与选定协议头不一致')
            key = self.workspace.save_protocol(doc, line, header, replacing=key)
            refresh()

        metadata = self.workspace.get('protocol_index', key) if key else None
        protocol_editor.Editor(parent, protocol, None, on_commit=store, header=definition, metadata=metadata)

    def header_form(self, win, frame):
        from header_form import HeaderRuleForm
        from header_rules import canonical, fingerprint
        presets_path=self.workspace.base/'header-presets.json'
        presets=json.loads(presets_path.read_text('utf8')) if presets_path.exists() else {}
        if not presets:
            presets={key:item for key,item in self.workspace.listing('header') if item.get('rule')}
        if not presets:
            ttk.Label(frame,text='缺少协议头模板，请检查 header-presets.json').pack()
            return
        layout=ttk.Panedwindow(frame,orient='horizontal')
        layout.pack(fill='both',expand=True,padx=8,pady=8)
        left=ttk.Frame(layout,width=230);right=ttk.Frame(layout)
        layout.add(left,weight=0);layout.add(right,weight=1)
        sidebar_header=ttk.Frame(left);sidebar_header.pack(fill='x',pady=(0,6))
        list_frame=ttk.Frame(left);list_frame.pack(fill='both',expand=True)
        tree=ttk.Treeview(list_frame,columns=('name',),show='headings',selectmode='browse')
        tree.heading('name',text='协议头名称');tree.column('name',width=220)
        tree.pack(side='left',fill='both',expand=True)
        scroll=ttk.Scrollbar(list_frame,command=tree.yview);scroll.pack(side='right',fill='y');tree.configure(yscrollcommand=scroll.set)
        meta=ttk.Frame(right);meta.pack(fill='x')
        name,name_entry=field(meta,0,'协议头名称')
        description,description_entry=field(meta,1,'说明')
        template_names={item['name']:key for key,item in presets.items()}
        template,template_box=field(meta,2,'快速填充模板',choices=list(template_names))
        legacy_notice = ttk.Label(meta, text='此历史协议头缺少可编辑的字段定义，可直接修改名称和说明。')
        active={'key':None,'format':'','source_rule':None,'description':'','draft':None,'previous':None,'baseline':None,'loading':False}
        # Scroll form content; reserve actions independently of the form height.
        actions=ttk.Frame(right);actions.pack(side='bottom',fill='x',pady=6)
        canvas=tk.Canvas(right,highlightthickness=0)
        bar=ttk.Scrollbar(right,command=canvas.yview);bar.pack(side='right',fill='y')
        canvas.configure(yscrollcommand=bar.set);canvas.pack(fill='both',expand=True)
        first=next(iter(presets.values()))['rule']
        editor=HeaderRuleForm(canvas,first)
        window=canvas.create_window((0,0),window=editor,anchor='nw')
        editor.bind('<Configure>',lambda event:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda event:canvas.itemconfigure(window,width=max(event.width,780)))
        def inputs_enabled(enabled):
            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)
            for parent in (meta,editor):
                for widget in descendants(parent):
                    if isinstance(widget,(ttk.Entry,ttk.Combobox,ttk.Checkbutton,ttk.Button)):
                        widget.state(['!disabled'] if enabled else ['disabled'])
                    elif isinstance(widget,tk.Text):widget.configure(state='normal' if enabled else 'disabled')
            if enabled:
                editor.update_states();editor.update_layout_states()
        def show_field_form(visible):
            canvas.itemconfigure(window, state='normal' if visible else 'hidden')
            if visible:
                legacy_notice.grid_remove()
            else:
                legacy_notice.grid(row=3, column=0, columnspan=2, sticky='w', pady=(6, 8))

        def snapshot():
            if active['key'] and active['source_rule'] is None:
                return (name.get(), description.get(), None, None)
            try:return (name.get(),description.get(),editor.get_rule(),editor.get_layout())
            except (ValueError,TypeError,StopIteration):return None
        buttons={}
        def update_actions(*args):
            if active['loading'] or not buttons:return
            selected_key=active['key']
            changed=bool(active['draft']) or (bool(selected_key) and (snapshot() is None or snapshot()!=active['baseline']))
            for label,enabled in (('保存',changed),('取消',changed),('删除',bool(selected_key))):
                buttons[label].state(['!disabled'] if enabled and not win.running else ['disabled'])
        def blank():
            active['loading']=True
            active.update(key=None,draft=None,baseline=None)
            name.set('');description.set('');template.set('')
            editor.set_rule(first);editor.set_layout(None);editor.tabs.select(0)
            show_field_form(True)
            editor.compatibility.set('点击左侧 + 新建协议头，或从 Agent 导入已有定义。')
            inputs_enabled(False)
            active['loading']=False
            update_actions()
        def refresh(select=None):
            active['loading']=True
            tree.delete(*tree.get_children())
            for key,item in self.workspace.listing('header'):
                tree.insert('','end',iid=key,values=(item['name'],))
            if active['draft']:tree.insert('','end',iid=active['draft'],values=('新建协议头',))
            if select and tree.exists(select):
                tree.selection_set(select);tree.focus(select);tree.see(select)
            active['loading']=False
        def fill(key,item):
            active['loading']=True
            inputs_enabled(True)
            active.update(key=key,format=item.get('format',''),source_rule=item.get('rule'),
                          description=item.get('description',''),after_layout_save=None)
            name.set(item['name']);description.set(item.get('description',''));template.set('')
            if item.get('rule'):
                editor.set_rule(item['rule'])
                editor.set_layout(item.get('layout'))
                editor.state(['!disabled'])
            else:
                editor.set_rule(first)
                editor.set_layout(None)
                active['source_rule']=None
            show_field_form(bool(active['source_rule']))
            editor.compatibility.set('历史分析协议保持原解析行为；下载字段不会覆盖其载荷偏移。' if item.get('format') else '此定义可用于 Agent 下载筛选。分析载荷位置需要由完整协议确定，不能从最小报文长度推断。')
            editor.tabs.select(0)
            active['baseline']=snapshot()
            active['loading']=False
            update_actions()
        def selected_header(event=None):
            if active['loading']:return
            selected_rows=tree.selection()
            if not selected_rows:return
            key=selected_rows[0]
            if key==active['key']:return
            if win.running:
                if active['key'] and tree.exists(active['key']):tree.selection_set(active['key'])
                return
            if active['draft']:
                active['draft']=None
                refresh(key)
            item=self.workspace.get('header',key)
            if item:fill(key,item)
        def use_template(event=None):
            key=template_names.get(template.get())
            if not key:return
            item=presets[key]
            if not active['key']:
                clear()
            active.update(format={'shenzhen12':'sz12','shenzhen3':'sz3','shenzhen6':'sz6'}.get(key,''),source_rule=item['rule'])
            name.set(item['name']);description.set('');editor.set_rule(item['rule']);editor.set_layout(item.get('layout'))
            show_field_form(True)
            editor.compatibility.set('已加载模板，请核对字段并使用原始报文样例验证。')
            update_actions()
        template_box.bind('<<ComboboxSelected>>',use_template)
        def clear():
            if win.running:return
            if active['draft']:
                tree.selection_set(active['draft']);tree.focus(active['draft']);name_entry.focus_set();return
            previous=active['key']
            draft=uuid.uuid4().hex
            active.update(key=draft,draft=draft,previous=previous)
            refresh(draft)
            fill(draft,dict(name='',description='',format='',rule=first))
            template.set(next(iter(template_names)))
            tree.focus_set();name_entry.focus_set()
            update_actions()
        def cancel():
            if win.running:return
            if active['draft']:
                key=active['previous']
                active['draft']=None
                records=self.workspace.listing('header')
                if not key or not self.workspace.get('header',key):key=records[0][0] if records else None
                refresh(key)
                if key:fill(key,self.workspace.get('header',key))
                else:blank()
            elif active['key']:
                fill(active['key'],self.workspace.get('header',active['key']))
        def remove():
            if win.running or not active['key']:return
            if active['draft']:cancel();return
            key=active['key'];item=self.workspace.get('header',key)
            references=[entry for _,entry in self.workspace.listing('protocol_index') if entry['header']==key]
            bindings=[entry for _,entry in self.workspace.listing('download_binding') if entry.get('header')==key]
            if references or bindings:
                messagebox.showinfo('协议头被引用',f'「{item["name"]}」仍有 {len(references)} 个线路协议组、{len(bindings)} 个下载关联引用，不能删除。',parent=win)
                return
            if not messagebox.askyesno('删除协议头',f'删除本机协议头「{item["name"]}」？此操作不删除 Agent 上的规则。',parent=win):return
            self.workspace.delete('header',key)
            records=self.workspace.listing('header');next_key=records[0][0] if records else None
            refresh(next_key)
            if next_key:fill(next_key,self.workspace.get('header',next_key))
            else:blank()
            win.status.set('协议头已删除。')
        def save():
            if win.running:return
            try:
                if active['key'] and active['source_rule'] is None:
                    key = active['key']
                    after_layout_save = active.get('after_layout_save')
                    item = self.workspace.update_header_metadata(key, name.get(), description.get())
                    refresh(key)
                    fill(key, item)
                    active['after_layout_save'] = after_layout_save
                    win.status.set('协议头名称和说明已保存。')
                    return
                rule=editor.get_rule()
                layout=editor.get_layout()
                fmt=active['format']
                if active['source_rule'] is not None and canonical(rule)!=canonical(active['source_rule']):
                    # Never apply changed extraction offsets to an unrelated legacy parser.
                    fmt=''
                key,created=self.workspace.store_header_definition(dict(name=name.get().strip(),description=description.get().strip(),format=fmt if layout is None else '',rule=rule,layout=layout),active['key'])
                previous=active['key']
                was_draft=bool(active['draft'])
                after_layout_save = active.get('after_layout_save')
                active['draft']=None
                refresh(key);fill(key,self.workspace.get('header',key))
                win.status.set(('结构已变化，已另建协议头，原引用保留。' if previous!=key and not was_draft else '协议头已保存。') if created else '相同结构的协议头已存在，已选中并复用。')
                if layout and after_layout_save:
                    after_layout_save(key)
            except (ValueError,TypeError) as exc:
                messagebox.showerror('协议头保存失败',str(exc),parent=win)
        def import_rules():
            site_box,choose=self.choose_site(win);site_box.destroy()
            try: agent=self.client(choose())
            except ValueError as exc: win.status.set(str(exc));return
            def imported(view):
                count=0
                errors=[]
                for entry in view['protocols']:
                    try:
                        _,created=self.workspace.store_header_definition(dict(name=entry['name'],format='',rule=entry['rule']))
                        count+=int(created)
                    except ValueError as exc:errors.append(str(exc))
                refresh(active['key']);win.status.set(f'已导入 {count} 个新协议头，相同定义已复用。')
                if errors:messagebox.showinfo('部分协议头未导入','\n'.join(errors),parent=win)
            self.admin_request(win,agent,lambda:agent.api('/api/system/config'),imported)
        ttk.Button(sidebar_header,text='+',width=3,command=clear).pack(side='right')
        buttons['删除']=ttk.Button(sidebar_header,text='−',width=3,command=remove)
        buttons['删除'].pack(side='right',padx=(0,6))
        ttk.Button(actions,text='从最近 Agent 导入',command=import_rules).pack(side='left',padx=(0,6),pady=4)
        for label,callback in (('取消',cancel),('保存',save)):
            buttons[label]=ttk.Button(actions,text=label,command=callback)
            buttons[label].pack(side='right',padx=(6,0),pady=4)
        def changed(*args):
            if not active['loading']:update_actions()
        variables=[name,description,editor.layout_enabled,*editor.variables.values(),*editor.layout_vars.values()]
        for row_vars,_ in editor.rows.values():variables.extend(row_vars.values())
        for var in variables:var.trace_add('write',changed)
        editor.json.bind('<<Modified>>',changed,add='+')
        editor.bind('<<HeaderChanged>>',changed)
        win.status.trace_add('write',changed)
        tree.bind('<<TreeviewSelect>>',selected_header)
        def refresh_headers(event=None):
            if active['draft']:
                refresh(active['draft']);return
            records=self.workspace.listing('header')
            key=active['key'] if active['key'] and self.workspace.get('header',active['key']) else records[0][0] if records else None
            refresh(key)
            if key:fill(key,self.workspace.get('header',key))
            else:blank()
        def focus_for_analysis(key, after_save):
            item = self.workspace.get('header', key)
            if not item:
                return
            active['draft'] = None
            refresh(key)
            fill(key, item)
            active['after_layout_save'] = after_save
            if item.get('rule'):
                records = self.workspace.listing('header')
                used_names = {self.workspace.normalized_name(value['name']) for _, value in records}
                base = item['name'] + '（分析）'
                candidate = base
                index = 2
                while self.workspace.normalized_name(candidate) in used_names:
                    candidate = f'{base} {index}'
                    index += 1
                name.set(candidate)
                editor.layout_enabled.set(True)
                editor.compatibility.set('请按协议文档或原始报文填写并验证完整结构。保存后回到新增协议组。')

                def show_layout():
                    if active['key'] == key:
                        offset = editor.packet_panel.winfo_rooty() - editor.winfo_rooty()
                        canvas.yview_moveto(offset / max(1, editor.winfo_height()))
                        editor.layout_widgets['payloadStart'].focus_set()

                frame.after_idle(show_layout)
            else:
                name_entry.focus_set()
            update_actions()

        frame.bind('<<RefreshHeaders>>',refresh_headers)
        refresh_headers()
        return focus_for_analysis


class SyncForm:
    def __init__(self, windows, win, frame):
        self.windows = windows
        self.win = win
        self.workspace = windows.workspace
        self.result = None
        form = ttk.Frame(frame)
        form.pack(fill='x')
        ttk.Label(form,text='Agent').grid(row=0,column=0,sticky='w')
        self.site_box,self.site = windows.choose_site(form)
        self.site_box.grid(row=0,column=1,sticky='ew')
        self.line=tk.StringVar();self.line_keys={}
        self.line_name,self.lines = field(form,1,'Agent线路',choices=())
        self.header,self.headers = field(form,2,'待下发协议头',choices=())
        self.analysis,self.analyses = field(form,3,'对应分析版本（可选）',choices=())
        self.analysis_keys = {}
        self.header_keys = {}
        self.site_box.bind('<<ComboboxSelected>>',lambda _e:self.reset(),add='+')
        self.lines.bind('<<ComboboxSelected>>',lambda _e:(self.line.set(self.line_keys.get(self.line_name.get(),'')),self.load_analyses()))
        self.headers.bind('<<ComboboxSelected>>',lambda _e:self.load_analyses())
        row = ttk.Frame(frame)
        row.pack(fill='x')
        for title,callback in [('读取Agent线路与本地包头',self.reload),('比较生效规则',self.compare),('下发同步',self.publish)]:
            button(row,title,callback)
        self.diff = tk.Text(frame,wrap='none',height=16)
        self.diff.pack(fill='both',expand=True)
        self.diff.configure(state='disabled')

    def render(self, content):
        self.diff.configure(state='normal')
        self.diff.delete('1.0','end')
        self.diff.insert('1.0',content)
        self.diff.configure(state='disabled')

    def reset(self):
        self.result = None
        self.line.set('');self.line_name.set('');self.line_keys.clear()
        self.analysis.set('')
        self.lines.configure(values=())
        self.render('请先读取所选Agent的线路')

    def reload(self):
        try:
            key = self.site()
            agent = self.windows.client(key)
        except ValueError as exc:
            self.win.status.set(str(exc))
            return
        self.header_keys={item['name']:key for key,item in self.workspace.listing('header') if item.get('rule')}
        self.headers.configure(values=list(self.header_keys))
        def done(config):
            if self.site() == key:
                self.line_keys={item['name']:item['id'] for item in config['lines']}
                self.lines.configure(values=list(self.line_keys))
                self.line.set('');self.line_name.set('');self.analysis.set('');self.result=None
        self.win.run(lambda:agent.api('/api/config'),done)

    def load_analyses(self):
        self.result = None
        self.analysis.set('')
        local_line=next((key for key,item in self.workspace.listing('line') if self.workspace.normalized_name(item['name'])==self.workspace.normalized_name(self.line_name.get())),self.line.get())
        self.analysis_keys = {f'{item["name"]} / {item["version"]}':key
                              for key,item in self.workspace.listing('protocol_index')
                              if item['line'] in (self.line.get(),local_line) and item['header'] == self.header_keys.get(self.header.get())}
        self.analyses.configure(values=list(self.analysis_keys))

    def read(self):
        rid,hid,sid = self.line.get(),self.header_keys.get(self.header.get()),self.site()
        if not rid or not hid:
            raise ValueError('请选择Agent线路和待下发协议头')
        header = self.workspace.get('header',hid)
        return self.windows.client(sid), sid, rid, hid, header

    def compare(self):
        try:
            agent,sid,rid,hid,header = self.read()
        except ValueError as exc:
            self.win.status.set(str(exc))
            return
        def done(remote):
            if (sid,rid,hid) != (self.site(),self.line.get(),self.header_keys.get(self.header.get())):
                return
            self.result = (sid,rid,hid,header,remote)
            remote_content = remote.get('content') or remote.get('rule')
            local_content = header['rule']
            status = sync_status(hid,header,remote)
            before = dict(name=remote.get('name',''),rule=remote_content)
            after = dict(name=header['name'],rule=local_content)
            lines = '\n'.join(difflib.unified_diff(
                json.dumps(before,ensure_ascii=False,indent=2,sort_keys=True).splitlines(),
                json.dumps(after,ensure_ascii=False,indent=2,sort_keys=True).splitlines(),
                fromfile='Agent生效规则',tofile='桌面规则',lineterm=''))
            self.render(status + '\n' + lines)
            self.win.status.set(status)
        self.win.run(lambda:agent.api('/api/rules/'+rid),done,
                     on_error=lambda exc:self.render(f'无法检查 · {exc}'))

    def publish(self):
        try:
            agent,sid,rid,hid,header = self.read()
            if not self.result or self.result[:4] != (sid,rid,hid,header):
                raise ValueError('请先比较所选规则与Agent生效版本')
        except ValueError as exc:
            self.win.status.set(str(exc))
            return
        field_note = {
            'shenzhen3':'\n深圳 3 号线旧下载车号偏移与桌面样本存在差异，请先核实现场规则。',
            'shenzhen6b':'\n深圳 6 号线支线仍需验证独立下载规则。'
        }.get(rid,'')
        if not messagebox.askyesno('下发下载规则',f'{self.workspace.get("site",sid)["name"]} / {self.line_name.get()}\n{header["name"]}'+field_note,parent=self.win):
            return
        expected = self.result[4]['sha256']
        analysis = self.analysis_keys.get(self.analysis.get())
        def run():
            from header_rules import requires_new_integer_codec
            if requires_new_integer_codec(header['rule']):
                version=agent.configuration().get('version','')
                numbers=re.match(r'^(\d+)\.(\d+)\.(\d+)',version)
                if not numbers or tuple(map(int,numbers.groups()))<(2,1,20):
                    raise ValueError('当前 Agent 不支持所选新增整数编码，请先升级到 2.1.20 或以上，再下发协议头。')
            saved = agent.api('/api/system/rules/'+rid,
                              dict(expectedSha256=expected,id=hid,name=header['name'],
                                   version=header['version'],rule=header['rule']))
            active = agent.api('/api/rules/'+rid)
            if active['sha256'] != saved['sha256'] or sync_status(hid,header,active) != '已同步':
                raise ValueError('Agent回读时规则已经变化，请重新比较')
            record = dict(site=sid,line=rid,header=hid,version=header['version'],sha256=active['sha256'],analysis=analysis)
            self.workspace.put('publication',f'{sid}:{rid}:{active["sha256"]}',record)
            self.workspace.put('download_binding',f'{sid}:{rid}',record)
            return active
        def done(active):
            self.result = (sid,rid,hid,header,active)
            self.render('已同步 · ' + active['sha256'])
        self.windows.admin_request(self.win,agent,run,done)


def sync_status(hid, header, remote):
    if not remote:
        return '无法检查'
    if not header or not header.get('rule'):
        return '待配置桌面下载规则'
    from header_rules import fingerprint
    remote_rule=remote.get('content') or remote.get('rule')
    try:
        if remote_rule and fingerprint(remote_rule)==fingerprint(header['rule']) and all(remote_rule.get(key,default)==header['rule'].get(key,default) for key,default in (('minimumLength',1),('minimumVehicleLength',1))):
            return '已同步'
    except ValueError:
        pass
    return '规则内容不同' if remote.get('content') else '待下发（Agent使用原规则）'



class DownloadWindow(Page):
    def build(self, windows):
        self.windows = windows
        self.browse_root = ''
        self.config = {}
        self.connected = ''
        self.upgrade_due = 0
        self.rules = {}
        self.paths = []
        self.legacy = {}
        self.page = 1
        self.history_visible = None
        self.history_tasks = {}
        self.history_refreshing = False
        self.pending_zip = None
        self.downloading_zip = False
        top = self.agent_toolbar = ttk.Frame(self,padding=(10,6))
        top.pack(fill='x')
        ttk.Label(top,text='Agent').pack(side='left',padx=(0,6))
        self.site_box,self.site = windows.choose_site(top,self.change_site)
        self.site_box.pack(side='left',padx=(0,8))
        self.site_box.configure(postcommand=self.reload_sites)
        self.connection = tk.StringVar(value='未连接')
        button(top,'连接 / 刷新',self.refresh_connection)
        button(top,'Agent管理',windows.sites)
        button(top,'协议编辑器',windows.protocols)
        self.connection_label = ttk.Label(self,textvariable=self.connection,style='Note.TLabel',padding=(10,0))
        self.connection_label.pack(fill='x')
        self.tabs = Notebook(self)
        self.tabs.pack(fill='both',expand=True,padx=10,pady=6)
        self.create_tab = ttk.Frame(self.tabs,padding=10)
        self.history_tab = ttk.Frame(self.tabs,padding=10)
        self.tabs.add(self.create_tab,text='新建任务')
        self.tabs.add(self.history_tab,text='任务记录')
        self.create_form()
        self.history_form()
        self.tabs.bind('<<NotebookTabChanged>>',self.tab_changed)
        self.history_timer = self.after(4500,self.auto_refresh)
        if self.site():
            self.connect()

    def close(self):
        if self.estimate_timer is not None:
            self.after_cancel(self.estimate_timer)
        self.after_cancel(self.history_timer)
        super().close()

    def refresh_connection(self):
        if self.running:
            return
        self.reload_sites(reconnect=False)
        self.connect(diagnose=True)

    def reload_sites(self, reconnect=True):
        sites = {item['name']:key for key,item in self.windows.workspace.listing('site')}
        previous = self.site()
        self.site_box.configure(values=list(sites))
        if self.site_box.get() not in sites:
            preferred = previous or self.windows.site_key()
            self.site_box.set(next((label for label,key in sites.items() if key==preferred),''))
        self.site = lambda:sites.get(self.site_box.get(),'')
        if not self.site() and len(sites)==1:
            self.site_box.current(0)
        if self.site()!=previous:
            self.change_site(reconnect=reconnect)

    def change_site(self, reconnect=True):
        key = self.site()
        if key:
            self.windows.workspace.put('settings','last_site',key)
        self.connected = ''
        self.set_analysis_link(None)
        self.browse_root = ''
        self.upgrade_due = 0
        self.config.clear()
        self.rules.clear()
        self.header_key.set('');self.header_name.set('')
        self.line_keys.clear()
        self.history_tree.delete(*self.history_tree.get_children())
        self.history_tasks.clear()
        self.pending_zip = None
        self.download_for_analysis = None
        self.update_history_actions()
        self.connection.set('未连接')
        self.paths.clear()
        self.legacy.clear()
        self.render_paths()
        if reconnect:
            self.connect()

    def connect(self, diagnose=False):
        if self.running:
            return
        try:
            key = self.site()
            agent = self.windows.client(key)
        except ValueError as exc:
            self.connection.set(str(exc))
            return
        site = agent.site
        managed = (diagnose and site['mode']=='ssh' and site.get('directory')
                   and site.get('ssh_auth')=='密码')
        self.connection.set('正在连接…')

        def finish(config, disk, update_note=''):
            self.upgrade_due = time.monotonic() + 30 if '稍后重试' in update_note else 0
            self.connected = key
            self.windows.workspace.put('settings','last_site',key)
            self.config = config
            self.rules = {item['id']:item for item in config['lines']}
            self.line_keys={item['name']:item['id'] for item in config['lines']}
            self.reload_headers()
            self.history_line_box.configure(values=('',*self.line_keys))
            free_gb = disk['usable'] / 10**9
            self.connection.set(f'已连接 · Agent {config.get("version","1.0.0")} · 导出磁盘可用空间 {free_gb:,.1f} GB')
            self.status.set(update_note or disk.get('warning') or '就绪')
            if update_note:
                self.connection.set(self.connection.get() + ' · ' + update_note)
            self.schedule_estimate()
            self.tab_changed()

        def request():
            if managed:
                secret = windows_credentials.read(key)
                health = detect(site,key,secret,include_disk=True,progress=self.progress)
                if health.get('passed'):
                    health['config'], health['update_note'] = ensure_current(agent, health['config'], self.windows.app.workspace.base, self.progress)
                return secret,health
            config = agent.configuration(timeout=10)
            config, update_note = ensure_current(agent, config, self.windows.app.workspace.base, self.progress)
            disk = agent.api('/api/disk',timeout=10)
            if not isinstance(disk,dict) or not isinstance(disk.get('usable'),(int,float)):
                raise ValueError('Agent 返回的磁盘状态无效。')
            return config,disk,update_note

        def ready(response):
            if key!=self.site():
                self.connect()
                return
            if not managed:
                finish(*response)
                return
            secret,health = response
            def show(result):
                if key!=self.site():
                    return
                info = result['info']
                if info['installed'] and not info['problem']:
                    self.windows.workspace.put('site',key,result['site'])
                if result['config'] is not None and result['disk'] is not None:
                    finish(result['config'],result['disk'],result.get('update_note', ''))
                    self.status.set(result.get('update_note') or ' · '.join(result['checks']))
                else:
                    self.connected = ''
                    self.connection.set('未连接')
                    self.status.set(' · '.join(result['checks']))
                    self.windows.show_site_detection(self,key,secret,result,on_started=show)
            show(health)

        def failed(exc):
            if key!=self.site():
                self.connect()
            else:
                self.connection.set('未连接')
                self.connected = ''
                self.status.set(str(exc))
                if diagnose:
                    messagebox.showerror('连接失败',str(exc),parent=self)
        self.run(request,ready,'正在检测 Agent…' if managed else '正在连接 Agent…',on_error=failed)

    def client(self):
        key = self.site()
        if not key or self.connected != key:
            self.status.set('请先连接当前Agent')
            return None
        return self.windows.client(key)

    def tab_changed(self,_event=None):
        if self.connected != self.site() or not self.connected:
            return
        if self.tabs.select() == str(self.history_tab):
            self.refresh_history()
        elif self.tabs.select() == str(self.create_tab):
            self.refresh_rule()

    def reload_headers(self):
        self.headers = {key:item for key,item in self.windows.workspace.listing('header') if item.get('rule')}
        self.header_keys = {f'{item["name"]} · {item.get("version", "")}':key for key,item in self.headers.items()}
        self.header_box.configure(values=('', *self.header_keys))
        self.line_keys.update(self.header_keys)
        if hasattr(self, 'history_line_box'):
            self.history_line_box.configure(values=('', *self.line_keys))
        if self.header_key.get() not in self.headers:
            self.header_key.set('');self.header_name.set('')
        self.update_query_actions()

    def set_analysis_link(self, key):
        self.analysis_key = key
        record = self.windows.workspace.get('protocol', key) if key else None
        self.analysis_digest = core.protocol_digest(record['protocol']) if record else None
        self.analysis_button.configure(text='已关联协议 ▾' if key else '关联分析协议 ▾')
        version = record['protocol'].get('version', '') if record else ''
        self.analysis_suggestion.set(f'已关联版本：{version}' if record else '')

    def analysis_choices(self):
        menu = self.analysis_menu
        menu.delete(0, 'end')
        menu.add_command(label='不关联', command=lambda:self.set_analysis_link(None))
        previous = self.windows.workspace.get('download_analysis', f'{self.site()}:{self.header_key.get()}', {})
        candidates = self.windows.workspace.listing('protocol_index')
        candidates.sort(key=lambda row: row[0] != previous.get('key'))
        for key, item in candidates:
            if self.header_key.get() and item['header'] != self.header_key.get():
                continue
            label = f"{item['line']} · {item['name']} · {item.get('version','')}"
            if key == previous.get('key'):
                label += '（上次确认）'
            menu.add_command(label=('✓ ' if key == self.analysis_key else '') + label,
                             command=lambda selected=key:self.set_analysis_link(selected))

    def choose_header(self, _event=None):
        header = self.header_keys.get(self.header_name.get(), '')
        self.header_key.set(header)
        self.set_analysis_link(None)
        if header:
            workspace = self.windows.workspace
            candidates = [(key, item) for key, item in workspace.listing('protocol_index') if item['header'] == header]
            if len(candidates) == 1:
                self.set_analysis_link(candidates[0][0])
            elif candidates:
                previous = workspace.get('download_analysis', f'{self.site()}:{header}', {})
                candidate = next((item for key, item in candidates if key == previous.get('key')), None)
                if candidate:
                    self.analysis_suggestion.set(f'上次确认版本：{candidate["version"]}，可从关联菜单选择')
                else:
                    self.analysis_suggestion.set('此包头有多个分析版本，可直接选择关联')
        self.update_query_actions()

    def refresh_rule(self):
        self.reload_headers()

    def create_form(self):
        style = ttk.Style(self)
        style.configure('Download.Caption.TLabel', font=('Microsoft YaHei UI', 11, 'bold'), foreground='#263747')
        line_height = int(self.tk.call('font', 'metrics', style.lookup('Note.TLabel', 'font'), '-linespace'))
        def note(parent, variable, wraplength, lines=2):
            area = ttk.Frame(parent, height=line_height * lines)
            area.pack_propagate(False)
            ttk.Label(area, textvariable=variable, style='Note.TLabel', wraplength=wraplength, anchor='w').pack(fill='both', expand=True)
            return area
        self.line_keys = {}
        self.header_key = tk.StringVar()
        self.headers = {}
        self.header_keys = {}
        body = ttk.Frame(self.create_tab)
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1, minsize=360)
        body.columnconfigure(1, weight=0, minsize=440)
        body.rowconfigure(0, weight=1)
        self.paths_panel = ttk.LabelFrame(body, text='HDFS 文件或目录', padding=12)
        self.paths_panel.grid(row=0, column=0, sticky='nsew', padx=(0, 12))
        toolbar = ttk.Frame(self.paths_panel)
        toolbar.pack(fill='x', pady=(0, 10))
        self.add_paths_button = ttk.Button(toolbar, text='浏览并添加', width=10, command=self.browse)
        self.add_paths_button.grid(row=0, column=0, sticky='w')
        self.path_count = tk.StringVar(value='尚未选择路径')
        self.path_count_label = ttk.Label(toolbar, textvariable=self.path_count, style='Note.TLabel', wraplength=0)
        self.path_count_label.grid(row=0, column=1, sticky='w', padx=(6, 4))
        toolbar.columnconfigure(1, weight=1)
        actions = ttk.Frame(toolbar)
        actions.grid(row=0, column=2, sticky='e')
        ttk.Button(actions, text='移除所选', width=10, command=self.remove_paths).pack(side='left', padx=(0, 4))
        ttk.Button(actions, text='清空列表', width=10, command=self.clear_paths).pack(side='left')

        def fit_path_toolbar(_event=None):
            # Keep the summary beside the browse button. Give the other actions
            # their own row when the current summary and all buttons cannot fit.
            needed = sum(widget.winfo_reqwidth() for widget in (self.add_paths_button, self.path_count_label, actions)) + 10
            separate_row = toolbar.winfo_width() < needed
            row, column = (1, 0) if separate_row else (0, 2)
            if int(actions.grid_info()['row']) != row:
                actions.grid_configure(row=row, column=column, columnspan=3 if separate_row else 1,
                                       pady=(6, 0) if separate_row else 0)

        toolbar.bind('<Configure>', fit_path_toolbar)
        self.path_count.trace_add('write', lambda *_args: toolbar.after_idle(fit_path_toolbar))

        self.estimate_timer = None
        self.estimate_generation = 0
        self.estimate_running = False
        self.estimate_pending = False
        table = ttk.Frame(self.paths_panel)
        table.pack(fill='both', expand=True)
        self.path_list = tk.Listbox(table, height=8, width=1, selectmode='extended', exportselection=False,
                                   font=('Microsoft YaHei UI', 10), background='white', relief='flat',
                                   highlightthickness=1, highlightbackground='#dce1e6', activestyle='none',
                                   selectbackground='#dce9f5', selectforeground='#162c42')
        self.path_vertical = ttk.Scrollbar(table, orient='vertical', command=self.path_list.yview)
        self.path_horizontal = ttk.Scrollbar(table, orient='horizontal', command=self.path_list.xview)
        self.path_list.configure(yscrollcommand=self.path_vertical.set, xscrollcommand=self.path_horizontal.set)
        self.path_list.grid(row=0, column=0, sticky='nsew')
        self.path_vertical.grid(row=0, column=1, sticky='ns')
        self.path_horizontal.grid(row=1, column=0, sticky='ew')
        table.columnconfigure(0, weight=1); table.rowconfigure(0, weight=1)
        self.path_list.bind('<Delete>', lambda _event: self.remove_paths())

        self.options_panel = ttk.Frame(body)
        self.options_panel.grid(row=0, column=1, sticky='nsew')
        self.create_actions = ttk.Frame(self.options_panel, padding=(0, 8, 0, 0))
        self.create_actions.pack(side='bottom', fill='x')
        self.sample_button = ttk.Button(self.create_actions, text='试读与匹配', command=lambda: self.query_action('sample'))
        self.sample_button.pack(side='left')
        self.submit_button = ttk.Button(self.create_actions, text='提交下载任务', command=lambda: self.query_action('submit'))
        self.submit_button.pack(side='right')
        output = ttk.LabelFrame(self.options_panel, text='输出格式', padding=(12, 8))
        output.pack(fill='x', pady=(0, 4))
        self.format = tk.StringVar(value=FORMATS['raw'])
        self.format_buttons = {}
        for column, (key, label) in enumerate(FORMATS.items()):
            choice = ttk.Radiobutton(output, text=label, variable=self.format, value=label, command=self.refresh_rule)
            choice.grid(row=0, column=column, sticky='w', padx=(0, 10) if column < 2 else 0)
            self.format_buttons[key] = choice
        output.columnconfigure(2, weight=1)
        header_row = ttk.Frame(output)
        header_row.grid(row=1, column=0, columnspan=3, sticky='ew', pady=(8, 4))
        header_row.columnconfigure(1, weight=1)
        self.header_name, self.header_box = field(header_row, 0, '协议包头', choices=('',), width=28)
        self.header_box.bind('<<ComboboxSelected>>', self.choose_header)
        self.header_box.configure(postcommand=self.reload_headers)
        self.analysis_key = None
        self.analysis_suggestion = tk.StringVar()
        self.analysis_button = ttk.Menubutton(header_row, text='关联分析协议')
        self.analysis_button.grid(row=0, column=2, padx=(4, 0))
        self.analysis_menu = tk.Menu(self.analysis_button, tearoff=False, postcommand=self.analysis_choices)
        self.analysis_button.configure(menu=self.analysis_menu)
        ttk.Label(header_row, textvariable=self.analysis_suggestion, style='Note.TLabel').grid(
            row=1, column=1, columnspan=2, sticky='w')

        self.conditions_panel = ttk.LabelFrame(self.options_panel, text='查询条件（UTC+08:00）', padding=(12, 4))
        self.conditions_panel.pack(fill='x')
        self.conditions_panel.columnconfigure(1, weight=1)
        self.start, self.end = tk.StringVar(), tk.StringVar()
        self.filter_widgets = []
        for row, label, var in [(0, '报文开始', self.start), (1, '报文结束（不含）', self.end)]:
            ttk.Label(self.conditions_panel, text=label, width=15).grid(row=row, column=0, sticky='w')
            widget = DateTimePicker(self.conditions_panel, variable=var, width=24)
            widget.grid(row=row, column=1, sticky='w', pady=(2, 4))
            self.filter_widgets.append(widget)
        self.advanced = {}
        for row, (title, key) in enumerate([('车辆', 'vehicles'), ('类型 / 周期码', 'types'), ('包序号', 'packages')], 2):
            ttk.Label(self.conditions_panel, text=title, width=15).grid(row=row, column=0, sticky='w')
            var = tk.StringVar()
            widget = ttk.Entry(self.conditions_panel, textvariable=var, width=24)
            widget.grid(row=row, column=1, sticky='w', pady=(2, 4))
            self.filter_widgets.append(widget)
            self.advanced[key] = var
        self.conditions_hint = tk.StringVar()
        note(self.conditions_panel, self.conditions_hint, 0).grid(row=5, column=0, columnspan=2, sticky='ew', pady=(4, 0))
        self.query_relaxed = None
        self.options_panel.bind('<Configure>', self.resize_query_rows)
        self.format.trace_add('write', self.update_format)
        self.update_format()
        self.reload_headers()

    def resize_query_rows(self, event):
        relaxed = event.height >= 550
        if relaxed == self.query_relaxed:
            return
        self.query_relaxed = relaxed
        style = ttk.Style(self)
        style.configure('Download.Filter.TEntry', padding=(1, 5) if relaxed else (1, 1))
        self.conditions_panel.configure(padding=(12, 12) if relaxed else (12, 4))
        for widget in self.filter_widgets:
            entry = widget.entry if isinstance(widget, DateTimePicker) else widget
            entry.configure(style='Download.Filter.TEntry')
            widget.grid_configure(pady=(8, 8) if relaxed else (2, 4))

    def update_format(self, *_args):
        original = self.format.get() == FORMATS['source']
        for widget in self.filter_widgets:
            widget.configure(state='disabled' if original else 'normal')
        self.update_query_actions()
        self.conditions_hint.set('原始 Parquet 不筛选报文。' if original else
                                 '查询条件均可留空，多个值用逗号分隔。\n按行首报文匹配，命中后导出整行。')

    def update_query_actions(self):
        enabled = bool(self.paths and not self.legacy and self.header_key.get() in self.headers)
        self.sample_button.state(['!disabled'] if enabled else ['disabled'])

    def render_paths(self):
        self.update_query_actions()
        self.schedule_estimate()
        self.path_count.set(f'已选 {len(self.paths)} 个路径' if self.paths else ('历史扫描范围' if self.legacy else '尚未选择路径'))
        self.path_list.delete(0,'end')
        for path in self.paths:
            self.path_list.insert('end',path)
        if self.legacy:
            self.path_list.insert('end','历史扫描范围：'+json.dumps(self.legacy,ensure_ascii=False))

    def schedule_estimate(self):
        self.estimate_generation += 1
        self.estimate_pending = True
        if self.estimate_timer is not None:
            self.after_cancel(self.estimate_timer)
        self.estimate_timer = self.after(250, self.start_estimate)

    def start_estimate(self):
        self.estimate_timer = None
        if self.estimate_running:
            return
        self.estimate_pending = False
        count = f'已选 {len(self.paths)} 个路径' if self.paths else ('历史扫描范围' if self.legacy else '尚未选择路径')
        if not self.paths or self.legacy:
            self.path_count.set(count)
            return
        if not self.connected or self.connected != self.site():
            return
        generation = self.estimate_generation
        payload = {'hdfsPaths': self.paths.copy()}
        agent = self.windows.client(self.site())
        self.estimate_running = True
        self.path_count.set(count + ' · 正在估算…')
        def ready(result):
            self.estimate_running = False
            if generation == self.estimate_generation:
                if isinstance(result, Exception):
                    self.path_count.set(count + ' · 估算失败')
                    self.status.set('HDFS 文件估算失败：' + str(result))
                else:
                    self.path_count.set(f'{count} · {result["files"]} 个文件 · {size(result["bytes"])}')
            if self.estimate_pending:
                self.start_estimate()
        def worker():
            try:
                result = agent.api('/api/files/preview', payload)
            except Exception as error:
                result = error
            self.jobs.put((ready, result))
        threading.Thread(target=worker, daemon=True).start()

    def remove_paths(self):
        indexes = set(self.path_list.curselection())
        self.paths = [path for index,path in enumerate(self.paths) if index not in indexes]
        if self.legacy and indexes:
            self.legacy.clear()
        self.render_paths()

    def clear_paths(self):
        self.paths.clear()
        self.legacy.clear()
        self.render_paths()

    def browse(self):
        agent = self.client()
        if not agent:
            return
        site = self.site()
        from hdfs_picker import HdfsPicker
        win = Window(self,'选择 HDFS 数据','1100x740')
        def apply(paths):
            if site != self.site():
                win.status.set('Agent 已切换，请关闭窗口后重新选择。')
                return False
            self.legacy.clear()
            self.paths = paths
            self.browse_root = picker.root_path
            self.render_paths()
        picker = HdfsPicker(win,agent,None,self.paths,apply)

    def query(self, for_sample=False):
        if not self.paths and not self.legacy:
            raise ValueError('请选择 HDFS 文件或目录')
        if not self.config.get('taskHeaderSelection'):
            raise ValueError('请等待 Agent 自动升级至 2.1.24 后重新连接')
        output = next(key for key,label in FORMATS.items() if label == self.format.get())
        header = self.headers.get(self.header_key.get())
        if (for_sample or output != 'source') and header is None:
            raise ValueError('请选择协议包头')
        # New tasks always choose explicit paths under the Agent-wide browser root.
        if self.legacy:
            raise ValueError('历史任务请重新选择 HDFS 文件或目录')
        query = dict(format=output, hdfsPaths=self.paths.copy(), start='', end='', vehicles=[], types=[], packages=[])
        if for_sample or output != 'source':
            query['header'] = dict(id=self.header_key.get(), name=header['name'], version=header.get('version','1'), rule=header['rule'])
        if self.analysis_key and not for_sample:
            entry = self.windows.workspace.get('protocol', self.analysis_key)
            if not entry or (header and entry['header'] != self.header_key.get()):
                raise ValueError('关联的分析协议已变化，请重新选择。')
            digest = core.protocol_digest(entry['protocol'])
            if digest != self.analysis_digest:
                raise ValueError('关联协议内容已修改，请重新选择版本。')
            query['analysisProtocol'] = self.analysis_key if len(self.analysis_key) == 64 else digest
            query['analysisProtocolSha256'] = digest
        if output != 'source':
            query.update(start=self.start.get(), end=self.end.get())
            for key,var in self.advanced.items():
                values = [value for value in re.split(r'[,，\s]+',var.get().strip()) if value]
                query[key] = values if key == 'vehicles' else [int(value) for value in values]
        return query

    def query_action(self, action):
        agent = self.client()
        if not agent:
            return
        try:
            query = self.query(for_sample=action == 'sample')
        except ValueError as exc:
            self.status.set(str(exc))
            return
        if action == 'submit' and query['format'] != 'source' and not (query['start'] and query['end']):
            if not self.config.get('optionalTimeFilters'):
                self.status.set('留空报文时间需要 Agent 2.1.25，请升级后重新连接。')
                return
        if action == 'submit' and query['format'] == 'source':
            note = '直接下载所选 HDFS 文件及目录下的全部已完成 Parquet 文件。\n不按报文时间、车辆、类型或包序号筛选，原文件内容保持不变。'
            if not messagebox.askyesno('确认取数范围',note,parent=self):
                return
        path = {'preview':'/api/files/preview','sample':'/api/files/sample','submit':'/api/tasks'}[action]
        site = self.site()
        analysis_key = self.analysis_key
        def done(data):
            if self.site() != site:
                return
            if action == 'preview':
                self.status.set(f'预计扫描 {data["files"]} 个文件 · {size(data["bytes"])}')
            elif action == 'sample':
                self.show_preview(data, query)
            elif self.site() == site:
                header = (query.get('header') or {}).get('id')
                if header and analysis_key and query.get('analysisProtocolSha256'):
                    self.windows.workspace.put('download_analysis', f'{site}:{header}', {'key': analysis_key})
                self.status.set(f'任务已提交 · {data["id"]}')
                self.tabs.select(self.history_tab)
                self.refresh_history()
        browse_root = self.browse_root
        def request():
            data = agent.api(path, query)
            if action == 'sample':
                data['_browseRoot'] = browse_root
            return data
        self.run(request,done,'正在处理下载请求…')

    def show_preview(self, data, query):
        if not hasattr(self, 'match_popup') or not self.match_popup.winfo_exists():
            from preview_result import PreviewResult
            popup = self.match_popup = tk.Toplevel(self)
            popup.title('试读与匹配')
            popup.transient(self.winfo_toplevel())
            width = min(1240, self.winfo_screenwidth() - 80)
            height = min(820, self.winfo_screenheight() - 100)
            popup.geometry(f'{width}x{height}')
            popup.minsize(min(960, width), min(620, height))
            popup.protocol('WM_DELETE_WINDOW', popup.destroy)
            popup.bind('<Escape>', lambda _event: popup.destroy())
            self.match_view = PreviewResult(popup, popup.destroy, self.sample_preview_file)
        self.match_view.render(data, query)
        self.match_popup.lift()
        self.match_popup.wait_visibility() if not self.match_popup.winfo_viewable() else None
        self.match_popup.grab_set()
        self.match_popup.focus_set()

    def sample_preview_file(self, source, query, done):
        from urllib.parse import urlsplit
        agent = self.client()
        site = self.site()
        if agent is None:
            done(None, '请先连接 Agent')
            return
        cached_root = getattr(self, 'browse_root', '')
        def request():
            root = cached_root or agent.api('/api/files', params={'path': ''})['root']
            base, target = urlsplit(root), urlsplit(source)
            prefix = base.path.rstrip('/') + '/'
            if (base.scheme and (base.scheme, base.netloc) != (target.scheme, target.netloc)) or not target.path.startswith(prefix):
                raise ValueError('所选文件不在当前 HDFS 根目录下')
            selected = dict(query)
            for key in ('paths', 'scanStart', 'scanEnd'):
                selected.pop(key, None)
            selected['hdfsPaths'] = [target.path[len(prefix):]]
            return agent.api('/api/files/sample', selected)
        def ready(data):
            if site == self.site():
                done(data)
        def failed(error):
            if site == self.site():
                done(None, error)
        # Separate worker so rapidly selecting another file cannot lose the last request.
        def worker():
            try:
                data = request()
                self.jobs.put((lambda value: ready(value), data))
            except Exception as error:
                self.jobs.put((lambda value: failed(value), error))
        threading.Thread(target=worker, daemon=True).start()

    def history_form(self):
        row = ttk.Frame(self.history_tab)
        row.pack(fill='x')
        filters = [('q','关键词',None),('line','协议包头',('',)),('state','状态',('',*STATES.values())),
                   ('format','格式',('',*FORMATS.values())),('pageSize','每页',('10','20','50','100'))]
        self.history = {}
        for col,(key,label,choices) in enumerate(filters):
            ttk.Label(row,text=label).grid(row=0,column=col*2,sticky='w',padx=(0,4))
            var = tk.StringVar(value='20' if key == 'pageSize' else '')
            widget = ttk.Entry(row,textvariable=var,width=18) if not choices else ttk.Combobox(
                row,textvariable=var,values=choices,state='readonly',width=13)
            widget.grid(row=0,column=col*2+1,padx=(0,8))
            self.history[key] = var
            if key == 'line':
                self.history_line_box = widget
            for key_binding in ('<Return>', '<KP_Enter>'):
                bind_action(widget, key_binding, lambda: self.refresh_history(1))
            widget.bind('<<ComboboxSelected>>',lambda _e:self.refresh_history(1))
        self.history_tree = self.windows.app.tree(self.history_tab,HISTORY_COLUMNS)
        for column in self.history_tree['columns']:
            self.history_tree.column(column, stretch=False)
        commands = [('查看详情', lambda: self.task_action('details')),
                    ('复用查询条件', lambda: self.task_action('reuse')),
                    ('取消任务', lambda: self.task_action('cancel')),
                    ('删除任务和结果', lambda: self.task_action('delete'))]
        self.history_context = tree_actions(self.history_tree, lambda: self.task_action('details'),
                                            commands, lambda _menu: self.update_history_actions())
        self.history_tree.bind('<<TreeviewSelect>>', self.update_history_actions)
        navigation = ttk.Frame(self.history_tab)
        navigation.pack(fill='x',pady=4)
        button(navigation,'查询 / 刷新',lambda:self.refresh_history(1))
        self.reuse_button = ttk.Button(navigation, text='复用查询条件', command=lambda: self.task_action('reuse'))
        self.reuse_button.pack(side='left', padx=(0, 6), pady=4)
        button(navigation,'上一页',lambda:self.refresh_history(max(1,self.page-1)))
        button(navigation,'下一页',lambda:self.refresh_history(self.page+1))
        self.history_status = tk.StringVar()
        ttk.Label(navigation,textvariable=self.history_status).pack(side='left',padx=6)
        self.download_button = ttk.Button(navigation, command=self.toggle_task_download)
        self.download_button.pack(side='right', pady=4)
        self.download_for_analysis = None
        self.add_download_button = ttk.Button(navigation, text='添加到分析', command=self.add_download_to_analysis)
        actions = ttk.Frame(self.history_tab)
        actions.pack(fill='x')
        actions.columnconfigure(1, weight=1)
        self.remote_task_button = ttk.Button(actions)
        self.remote_task_button.grid(row=0, column=0, sticky='w', pady=4)
        self.update_history_actions()

    def update_history_actions(self, _event=None):
        task = self.history_tasks.get(selected(self.history_tree))
        downloading = self.downloading_zip
        self.reuse_button.state(['!disabled'] if task and not downloading else ['disabled'])

        state = task['state'] if task else None
        active = state in ('QUEUED', 'RUNNING', 'CANCELLING')
        cancellable = active and not downloading and state != 'CANCELLING' and not task.get('cancelRequested')
        deletable = state in STATES and not active and not downloading
        for label, enabled in [('查看详情', task and not downloading), ('复用查询条件', task and not downloading),
                               ('取消任务', cancellable), ('删除任务和结果', deletable)]:
            self.history_context.entryconfigure(label, state='normal' if enabled else 'disabled')
        if active:
            self.remote_task_button.configure(text='取消任务', command=lambda: self.task_action('cancel'))
            self.remote_task_button.state(['!disabled'] if cancellable else ['disabled'])
            self.remote_task_button.grid()
        else:
            self.remote_task_button.grid_remove()

        self.download_button.configure(text='取消下载' if downloading else '下载文件')
        enabled = not self.stop.is_set() if downloading else self.can_download_task(task)
        self.download_button.state(['!disabled'] if enabled else ['disabled'])
        if self.analysis_download_path() and not downloading:
            if not self.add_download_button.winfo_manager():
                self.add_download_button.pack(side='right', padx=6, pady=4)
        else:
            self.add_download_button.pack_forget()

    def analysis_download_path(self):
        download = self.download_for_analysis
        if download and download[:2] == (self.site(), selected(self.history_tree)):
            return download[2]
        return None

    def add_download_to_analysis(self):
        path = self.analysis_download_path()
        if path is None:
            return
        app = self.windows.app
        if app.busy:
            self.status.set('数据分析正在处理任务，可稍后再次点击添加。')
            return
        if not path.is_file():
            self.status.set('找不到已下载的 ZIP 文件。')
            return
        app.show_page('数据分析')
        app.add_analysis_files([str(path)])

    @staticmethod
    def can_download_task(task):
        return bool(task and task.get('sha256') and task['state'] in ('SUCCEEDED', 'PARTIAL'))

    def toggle_task_download(self):
        if self.downloading_zip:
            self.stop.set()
            self.status.set('正在取消下载…')
            self.update_history_actions()
        else:
            self.task_action('download')

    def refresh_history(self,page=None):
        agent = self.client()
        if not agent or self.running:
            return
        params = {key:var.get() for key,var in self.history.items()}
        params['line']=self.line_keys.get(params['line'],'')
        params.update(page=self.page if page is None else page)
        params['state'] = next((key for key,label in STATES.items() if label == params['state']),'')
        params['format'] = next((key for key,label in FORMATS.items() if label == params['format']),'')
        site = self.site()
        def display(data):
            if self.site() != site:
                return
            self.page = data['page']
            self.history_status.set(f'第 {self.page} / {data["pages"]} 页，共 {data["total"]} 条')
            tree = self.history_tree
            selection = selected(tree)
            self.history_tasks = {item['id']:item for item in data['items']}
            tree.delete(*tree.get_children())
            columns = tree['columns']
            label_font = ttk.Style(tree).lookup('Treeview','font') or 'TkDefaultFont'
            text_font = font.Font(root=tree,font=label_font)
            widths = {key: width for key, _, width in HISTORY_COLUMNS}
            for item in data['items']:
                query = item['query']
                found = f'{item.get("completedFiles",0) or 0}/{item.get("files",0) or 0} 文件'
                if query['format'] != 'source':
                    found += f' · {item.get("matched",0) or 0} 命中行'
                values = (item['created'],(query.get('header') or {}).get('name') or ('原始 Parquet' if query['format']=='source' else self.rules.get(query.get('line'),{}).get('protocolName','历史协议')),
                          FORMATS.get(query['format'],query['format']),STATES.get(item['state'],item['state']),found,
                          ' '.join((item.get('message') or '').splitlines()))
                tree.insert('','end',iid=item['id'],values=values)
                for column,value in zip(columns,values):
                    widths[column] = max(widths[column],text_font.measure(str(value))+16)
            for column,width in widths.items():
                tree.column(column,width=width)
            if selection and tree.exists(selection):
                tree.selection_set(selection)
            self.update_history_actions()

        def complete():
            self.history_refreshing = False
            pending, self.pending_zip = self.pending_zip, None
            if pending and pending[0] == self.site():
                self.save_task_zip(agent, pending[1])

        def loaded(data):
            try:
                display(data)
            finally:
                complete()

        def failed(error):
            if site == self.site():
                self.status.set('刷新任务记录失败：' + str(error))
            complete()

        self.history_refreshing = True
        self.run(lambda: agent.api('/api/tasks', params=params, timeout=15), loaded, None, on_error=failed)

    def auto_refresh(self):
        if self.upgrade_due and time.monotonic() >= self.upgrade_due and not self.running:
            self.upgrade_due = 0
            self.connect()
        elif self.connected and self.winfo_ismapped() and self.tabs.select() == str(self.history_tab) and not self.running:
            self.refresh_history()
        self.history_timer = self.after(4500,self.auto_refresh)

    def task_action(self, action):
        key = selected(self.history_tree)
        if not key:
            self.status.set('请先选择一条任务记录。')
            return
        agent = self.client()
        if not agent:
            return
        if action == 'download':
            if self.history_refreshing:
                self.pending_zip = (self.site(), key)
                self.status.set('正在刷新任务记录，完成后打开保存窗口…')
            elif self.running:
                self.status.set('正在处理其他操作，请稍候再下载 ZIP。')
            else:
                self.save_task_zip(agent, key)
            return
        if self.running:
            self.status.set('正在处理其他操作，请稍候重试。')
            return
        endpoint = '/api/tasks/'+key
        if action in ('cancel','delete'):
            message = '取消远端下载任务？' if action == 'cancel' else '删除此Agent的远端任务及其结果？'
            if not messagebox.askyesno('确认操作',f'{self.site()[:5]} / {key}\n{message}',parent=self):
                return
            if action == 'delete':
                self.windows.admin_request(self,agent,lambda:agent.api(endpoint+'/delete',{'confirmation':'delete-task'}),
                                           lambda _data:self.refresh_history())
            else:
                self.run(lambda:agent.api(endpoint+'/cancel',{}),lambda _data:self.refresh_history())
            return
        def done(data):
            if action == 'details':
                self.show_task_details(data)
            elif action == 'reuse':
                self.reuse(data['query'])
        site = self.site()
        self.run(lambda: agent.api(endpoint), lambda data: done(data) if site == self.site() else None)

    def show_task_details(self, task):
        win = self.windows.text_window(self, '任务详情', format_task_details(task))
        actions = ttk.Frame(win, padding=(10, 0, 10, 8))
        actions.pack(side='bottom', fill='x', before=win.winfo_children()[0])
        ttk.Button(actions, text='查看原始 JSON', command=lambda: self.windows.text_window(
            win, '任务详情 · 原始 JSON', json.dumps(task, ensure_ascii=False, indent=2))).pack(side='left')
        ttk.Button(actions, text='关闭', command=win.destroy).pack(side='right')
        win.bind('<Escape>', lambda _event: win.destroy())

    def save_task_zip(self, agent, key):
        task = self.history_tasks.get(key)
        if not self.can_download_task(task):
            self.status.set('所选任务当前没有可下载结果。')
            return
        query = task['query']
        prefix = {'source': 'original-parquet', 'parquet': 'filtered-parquet'}.get(query['format'], 'raw-bin')
        line = re.sub(r'[^A-Za-z0-9_-]', '_', query.get('line') or 'source')
        self.status.set('请选择 ZIP 的保存位置。')
        self.running = True
        try:
            target = filedialog.asksaveasfilename(parent=self.winfo_toplevel(), title='保存或续传 ZIP',
                initialdir=str(self.windows.workspace.base), defaultextension='.zip',
                initialfile=f'{prefix}-{line}-{key}.zip', filetypes=[('ZIP', '*.zip')])
        finally:
            self.running = False
        if not target:
            self.status.set('已取消保存。')
            return
        self.last_percent = -1
        self.downloading_zip = True
        self.download_for_analysis = None
        site = self.site()
        self.update_history_actions()

        def finished(result):
            self.downloading_zip = False
            self.update_history_actions()
            self.status.set(f'已下载并校验：{result}')
            if self.site() == site and query['format'] in ('source', 'parquet'):
                self.download_for_analysis = (site, key, Path(result))
                self.update_history_actions()

        def failed(error):
            self.downloading_zip = False
            self.update_history_actions()
            if self.stop.is_set() and isinstance(error, InterruptedError):
                self.status.set('已取消下载。再次选择同一保存位置可续传。')
            else:
                self.windows.text_window(self, '下载失败 · 诊断详情', ''.join(traceback.format_exception(error)))

        self.run(lambda: agent.download(key, target, self.download_progress, self.stop),
                 finished, '正在连接 Agent 下载 ZIP…', on_error=failed)
        self.update_history_actions()

    def download_progress(self, offset, size_total):
        percent = 100*offset/max(1,size_total)
        if percent >= getattr(self,'last_percent',-1) + 1 or offset == size_total:
            self.last_percent = percent
            message = '正在校验 ZIP…' if offset == size_total else f'正在下载 · {percent:.0f}%'
            def show(value):
                if not self.stop.is_set():
                    self.status.set(value)
            self.jobs.put((show, message))

    def reuse(self, query):
        self.set_analysis_link(self.windows.query_protocol(query))
        self.reload_headers()
        header_id = (query.get('header') or {}).get('id', '')
        self.header_key.set(header_id if header_id in self.headers else '')
        self.header_name.set(next((name for name,key in self.header_keys.items() if key == self.header_key.get()), ''))
        self.format.set(FORMATS[query['format']])
        self.start.set((query.get('start') or '').replace('T',' '))
        self.end.set((query.get('end') or '').replace('T',' '))
        self.paths = query.get('hdfsPaths') or []
        self.legacy = {key:query[key] for key in ('paths','scanStart','scanEnd') if query.get(key) is not None}
        for key,var in self.advanced.items():
            var.set(', '.join(map(str,query.get(key) or [])))
        self.render_paths()
        self.tabs.select(self.create_tab)
        self.refresh_rule()

