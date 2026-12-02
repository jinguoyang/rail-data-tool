"""Explorer-style HDFS browsing; all selections stay local until applied."""
from datetime import datetime
import tkinter as tk
from tkinter import ttk


class HdfsPicker(ttk.Frame):
    LIMIT = 100
    PAGE_SIZE = 100

    def __init__(self, window, agent, line, paths, on_apply, initial_path=''):
        super().__init__(window, padding=(14, 10))
        self.window, self.agent, self.line = window, agent, line
        self.on_apply = on_apply
        self.current = ''
        self.root_path = 'HDFS'
        self.entries = {}
        self.chosen = set(paths)
        self.loading = False
        self.truncated = False
        self.paged = False
        self.page = self.pages = 1
        self.total = 0
        self.search_job = None
        self.page_info = tk.StringVar(master=self)
        self.page_target = tk.StringVar(master=self,value='1')
        self.search = tk.StringVar(master=self)
        self.summary = tk.StringVar(master=self)
        self.details = tk.StringVar(master=self)
        self.hint = tk.StringVar(master=self, value='勾选文件或目录；双击目录进入，空格切换勾选。')
        self.pack(fill='both', expand=True)
        window.minsize(940, 620)
        style = ttk.Style(self)
        style.configure('Hdfs.Treeview', rowheight=32)
        style.configure('Hdfs.Icon.TButton', font=('Segoe UI Symbol', 14), padding=(6, 3))
        style.configure('Hdfs.Breadcrumb.TButton', padding=(5, 4))
        style.configure('Hdfs.Caption.TLabel', font=('Microsoft YaHei UI', 11, 'bold'), foreground='#263747')
        style.configure('Hdfs.Note.TLabel', foreground='#65758b')

        # Reserve the actions before giving the file list its remaining space.
        footer = ttk.Frame(self, padding=(0, 10, 0, 0))
        footer.pack(side='bottom', fill='x')
        ttk.Label(footer, textvariable=self.summary, style='Hdfs.Note.TLabel').pack(side='left')
        self.apply_button = ttk.Button(footer, text='添加所选', command=self.apply)
        self.apply_button.pack(side='right', padx=(8, 0))
        ttk.Button(footer, text='取消', command=window.close).pack(side='right')

        nav = ttk.Frame(self)
        nav.pack(fill='x')
        self.up_button = ttk.Button(nav, text='↑', width=3, style='Hdfs.Icon.TButton', command=self.up)
        self.up_button.pack(side='left', padx=(0, 4))
        self.home_button = ttk.Button(nav, text='⌂', width=3, style='Hdfs.Icon.TButton', command=lambda: self.go(''))
        self.home_button.pack(side='left', padx=(0, 4))
        self.refresh_button = ttk.Button(nav, text='↻', width=3, style='Hdfs.Icon.TButton', command=lambda: self.go(self.current))
        self.refresh_button.pack(side='right', padx=(4, 0))
        for widget, text in ((self.up_button, '上一级 · Alt+↑'), (self.home_button, '根目录 · Alt+Home'), (self.refresh_button, '刷新 · F5')):
            self.tooltip(widget, text)
        address = ttk.Frame(nav, relief='solid', borderwidth=1, padding=2)
        address.pack(side='left', fill='x', expand=True)
        self.address = tk.Canvas(address, height=36, background='white', highlightthickness=0)
        self.address.pack(fill='x', expand=True)
        self.crumbs = ttk.Frame(self.address)
        self.crumb_window = self.address.create_window(0, 0, window=self.crumbs, anchor='nw')
        self.crumbs.bind('<Configure>', self.scroll_crumbs)
        self.address.bind('<Configure>', self.scroll_crumbs)
        self.address.bind('<MouseWheel>', lambda event: self.address.xview_scroll(-1 if event.delta > 0 else 1, 'units'))
        ttk.Label(self, textvariable=self.hint, style='Hdfs.Note.TLabel').pack(anchor='w', pady=(8, 10))

        body = ttk.Panedwindow(self, orient='horizontal')
        body.pack(fill='both', expand=True)
        files = ttk.Frame(body)
        selected = ttk.Frame(body, padding=(14, 0, 0, 0), width=270)
        body.add(files, weight=4)
        body.add(selected, weight=1)
        filters = ttk.Frame(files)
        filters.pack(fill='x', pady=(0, 8))
        ttk.Label(filters, text='文件与目录', style='Hdfs.Caption.TLabel').pack(side='left')
        self.search_entry = ttk.Entry(filters, textvariable=self.search, width=20)
        self.search_entry.pack(side='right')
        ttk.Label(filters, text='筛选名称', style='Hdfs.Note.TLabel').pack(side='right', padx=6)
        self.search.trace_add('write', self.filter_changed)
        pager = ttk.Frame(files)
        pager.pack(side='bottom',fill='x',pady=(6,0))
        self.previous = ttk.Button(pager,text='上一页',command=lambda:self.go(self.current,self.page-1,keep_search=True))
        self.previous.pack(side='left')
        self.next = ttk.Button(pager,text='下一页',command=lambda:self.go(self.current,self.page+1,keep_search=True))
        self.next.pack(side='left',padx=(6,10))
        ttk.Label(pager,textvariable=self.page_info,style='Hdfs.Note.TLabel').pack(side='left')
        ttk.Label(pager,text='页码').pack(side='left',padx=(12,4))
        self.page_entry = ttk.Entry(pager,textvariable=self.page_target,width=6,justify='center')
        self.page_entry.pack(side='left',padx=(0,4))
        for key in ('<Return>','<KP_Enter>'):
            self.page_entry.bind(key,self.jump_to_page)
        self.jump_button = ttk.Button(pager,text='跳转',command=self.jump_to_page)
        self.jump_button.pack(side='left')
        table = ttk.Frame(files)
        table.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(table, columns=('name', 'kind', 'size', 'modified'), show='tree headings',
                                selectmode='extended', style='Hdfs.Treeview')
        self.tree.column('#0', width=57, minwidth=57, stretch=False)
        for key, title, width, anchor in (('name', '名称', 270, 'w'), ('kind', '类型', 75, 'w'), ('size', '大小', 85, 'e'), ('modified', '修改时间', 155, 'w')):
            self.tree.heading(key, text=title, anchor='w')
            self.tree.column(key, width=width, minwidth=65, anchor=anchor)
        self.icons = {(kind, checked): self.icon(kind, checked) for kind in ('folder', 'file', 'header') for checked in (False, True)}
        self.tree.heading('#0', command=self.toggle_visible)
        scrollbar = ttk.Scrollbar(table, command=self.tree.yview)
        horizontal = ttk.Scrollbar(table, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        scrollbar.grid(row=0, column=1, sticky='ns')
        horizontal.grid(row=1, column=0, sticky='ew')
        table.rowconfigure(0, weight=1); table.columnconfigure(0, weight=1)
        self.tree.tag_configure('unsupported', foreground='#98a2b3')
        self.tree.bind('<Button-1>', self.click_check)
        self.tree.bind('<Double-1>', self.activate)
        self.tree.bind('<Return>', self.activate)
        self.tree.bind('<space>', self.toggle_highlighted)
        self.tree.bind('<Control-a>', self.highlight_all)
        self.tree.bind('<BackSpace>', lambda _event: self.up())
        ttk.Label(files, text='Ctrl / Shift 多选后，按空格统一勾选；表头复选框全选当前页。', style='Hdfs.Note.TLabel', wraplength=520).pack(anchor='w', pady=(8, 0))

        selected_top = ttk.Frame(selected)
        selected_top.pack(fill='x', pady=(0, 8))
        self.selected_title = ttk.Label(selected_top, text='已选路径', style='Hdfs.Caption.TLabel')
        self.selected_title.pack(side='left')
        self.clear_button = ttk.Button(selected_top, text='清空', width=5, command=self.clear)
        self.clear_button.pack(side='right')
        selected_table=ttk.Frame(selected); selected_table.pack(fill='both',expand=True)
        self.selected_tree = ttk.Treeview(selected_table, columns=('path',), show='headings', selectmode='extended', height=6, style='Hdfs.Treeview')
        self.selected_tree.heading('path', text='跨目录保留选择', anchor='w')
        self.selected_tree.column('path', width=240, minwidth=130)
        selected_scroll=ttk.Scrollbar(selected_table,orient='horizontal',command=self.selected_tree.xview)
        selected_vertical=ttk.Scrollbar(selected_table,command=self.selected_tree.yview)
        self.selected_tree.configure(xscrollcommand=selected_scroll.set,yscrollcommand=selected_vertical.set)
        self.selected_tree.grid(row=0,column=0,sticky='nsew')
        selected_vertical.grid(row=0,column=1,sticky='ns')
        selected_scroll.grid(row=1,column=0,sticky='ew')
        selected_table.rowconfigure(0,weight=1);selected_table.columnconfigure(0,weight=1)
        self.remove_button = ttk.Button(selected, text='移除所选', command=self.remove_selected)
        self.remove_button.pack(anchor='e', pady=(8, 0))
        ttk.Label(selected, textvariable=self.details, style='Hdfs.Note.TLabel', wraplength=240).pack(fill='x', pady=(8, 0))
        self.selected_tree.bind('<<TreeviewSelect>>', self.selected_detail)
        self.selected_tree.bind('<Delete>', lambda _event: self.remove_selected())
        window.bind('<Alt-Up>', lambda _event: self.up())
        window.bind('<Alt-Home>', lambda _event: self.go(''))
        window.bind('<F5>', lambda _event: self.go(self.current))
        self.render_selected()
        self.go(initial_path)

    def tooltip(self, widget, text):
        tip = [None]
        def hide(_event=None):
            if tip[0] is not None:
                tip[0].destroy(); tip[0] = None
        def show(_event=None):
            hide()
            tip[0] = tk.Toplevel(widget)
            tip[0].overrideredirect(True)
            tip[0].geometry(f'+{widget.winfo_rootx()}+{widget.winfo_rooty()+widget.winfo_height()+4}')
            ttk.Label(tip[0], text=text, padding=(8, 4), relief='solid', borderwidth=1).pack()
        widget.bind('<Enter>', show)
        widget.bind('<Leave>', hide)
        widget.bind('<ButtonPress>', hide, add='+')
        widget.bind('<Destroy>', hide, add='+')

    def icon(self, kind, checked):
        image = tk.PhotoImage(master=self, width=40 if kind != 'header' else 18, height=18)
        image.put('#4b7bec' if checked else '#b9c3d1', to=(1, 2, 15, 16))
        image.put('#4b7bec' if checked else 'white', to=(2, 3, 14, 15))
        if checked:
            for x, y in ((4, 8), (5, 9), (6, 10), (7, 11), (8, 10), (9, 9), (10, 8), (11, 7), (12, 6)):
                image.put('white', to=(x, y, x+1, y+2))
        if kind == 'folder':
            image.put('#dca52a', to=(21, 5, 39, 16)); image.put('#e7b348', to=(22, 2, 30, 6))
            image.put('#f3cc67', to=(21, 7, 39, 16))
        elif kind == 'file':
            image.put('#9ba9bb', to=(24, 2, 36, 16)); image.put('#f4f8ff', to=(25, 3, 35, 15))
            for y in (6, 9, 12): image.put('#93b0d6', to=(27, y, 33, y+1))
        return image

    @staticmethod
    def eligible(item):
        return item['directory'] or item['name'].lower().endswith('.parquet')

    def scroll_crumbs(self, _event=None):
        self.address.configure(scrollregion=self.address.bbox('all'))
        self.address.xview_moveto(1)

    def render_crumbs(self):
        for widget in self.crumbs.winfo_children(): widget.destroy()
        parts = [(self.root_path, '')]
        path = ''
        for part in self.current.split('/'):
            if part:
                path = path + '/' + part if path else part
                parts.append((part, path))
        for index, (label, target) in enumerate(parts):
            if index: ttk.Label(self.crumbs, text='›', style='Hdfs.Note.TLabel').pack(side='left', padx=2)
            ttk.Button(self.crumbs, text=label, style='Hdfs.Breadcrumb.TButton', command=lambda target=target: self.go(target)).pack(side='left')

    def filter_changed(self,*_args):
        if self.loading:
            return
        if not self.paged:
            self.render_files()
            return
        self.cancel_filter()
        self.search_job = self.after(250,self.apply_filter)

    def apply_filter(self):
        self.search_job = None
        self.go(self.current,keep_search=True)

    def cancel_filter(self):
        if self.search_job is not None:
            self.after_cancel(self.search_job)
            self.search_job = None

    def destroy(self):
        self.cancel_filter()
        super().destroy()

    def jump_to_page(self,_event=None):
        if self.loading or self.window.running or self.pages <= 1:
            return 'break'
        try:
            target = int(self.page_target.get().strip(),10)
        except ValueError:
            target = 0
        if not 1 <= target <= self.pages:
            self.window.status.set(f'请输入 1 至 {self.pages:,} 的有效页码。')
            self.page_entry.focus_set()
            self.page_entry.selection_range(0,'end')
        elif target != self.page or self.search_job is not None:
            self.go(self.current,target,keep_search=True)
        else:
            self.page_target.set(str(self.page))
        return 'break'

    def go(self, path, page=1, *, keep_search=False):
        if self.loading or self.window.running:
            return
        if self.search_job is not None and keep_search:
            page = 1
        self.cancel_filter()
        params = {'path':path,'page':page,'pageSize':self.PAGE_SIZE}
        if self.line:
            params['line'] = self.line
        query = self.search.get().strip() if keep_search else ''
        if query:
            params['q'] = query
        self.loading = True
        self.update_actions()

        def ready(response):
            self.current, self.root_path = response['path'], response['root']
            self.entries = {item['path']: item for item in response['entries']}
            self.truncated = response.get('truncated',False)
            self.paged = 'page' in response
            self.page = response.get('page',1)
            self.pages = response.get('pages',1)
            self.page_target.set(str(self.page))
            self.total = response.get('total',len(self.entries))
            if not keep_search:
                self.search.set('')
            self.loading = False
            self.tree.selection_remove(self.tree.selection())
            self.tree.yview_moveto(0)
            self.render_crumbs()
            self.render_files()
            self.update_actions()
            warning = ' · 旧版 Agent 的目录列表已截断，升级后可查看全部' if self.truncated else ''
            self.window.status.set(self.root_path + warning)

        def failed(error):
            self.loading = False
            self.update_actions()
            self.window.status.set('目录读取失败：' + str(error))

        self.window.run(lambda: self.agent.api('/api/files',params=params), ready,
                        '正在读取 HDFS 目录…', on_error=failed)

    def up(self):
        if self.current: self.go(self.current.rpartition('/')[0])
        return 'break'

    def visible(self):
        if self.paged:
            return list(self.entries.values())
        query = self.search.get().strip().casefold()
        return sorted((item for item in self.entries.values() if query in item['name'].casefold()),
                      key=lambda item: (not item['directory'], item['name'].casefold()))

    def render_files(self):
        selected = self.tree.selection()
        focus = self.tree.focus()
        position = self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        items = self.visible()
        for item in items:
            kind = 'folder' if item['directory'] else 'file'
            stamp = datetime.fromtimestamp(item['modified']/1000).strftime('%Y-%m-%d %H:%M') if item.get('modified') else '—'
            size = '' if item['directory'] else f"{item['bytes']/1024:,.1f} KB" if item['bytes'] < 1024*1024 else f"{item['bytes']/1024**2:,.2f} MB"
            self.tree.insert('', 'end', iid=item['path'], image=self.icons[kind, item['path'] in self.chosen],
                             values=(item['name'], '文件夹' if item['directory'] else 'Parquet' if self.eligible(item) else '其他文件', size, stamp),
                             tags=() if self.eligible(item) else ('unsupported',))
        self.tree.selection_set([path for path in selected if self.tree.exists(path)])
        if focus and self.tree.exists(focus): self.tree.focus(focus)
        self.tree.yview_moveto(position)
        candidates = [item['path'] for item in items if self.eligible(item)]
        self.tree.heading('#0', image=self.icons['header', bool(candidates) and all(path in self.chosen for path in candidates)])
        self.hint.set('勾选文件或目录，双击目录进入')
        count = self.total if self.paged else len(items)
        suffix = ' · 旧版列表已截断' if self.truncated else ''
        self.page_info.set(f'第 {self.page} / {self.pages} 页 · 共 {count:,} 项' + suffix)

    def set_checked(self, paths):
        paths = [path for path in paths if path in self.entries and self.eligible(self.entries[path])]
        if not paths or self.loading: return
        if all(path in self.chosen for path in paths):
            self.chosen.difference_update(paths)
        else:
            new = set(paths) - self.chosen
            if len(self.chosen) + len(new) > self.LIMIT:
                self.window.status.set('最多选择 100 个路径，请先移除部分已选项。'); return
            self.chosen.update(paths)
        self.render_files(); self.render_selected()

    def click_check(self, event):
        if self.tree.identify_region(event.x, event.y) == 'tree' and self.tree.identify_column(event.x) == '#0':
            path = self.tree.identify_row(event.y)
            if path:
                self.tree.focus_set()
                if path not in self.tree.selection(): self.tree.selection_set(path)
                self.tree.focus(path)
                self.set_checked([path])
            return 'break'

    def activate(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonPress and self.tree.identify_column(event.x) == '#0': return 'break'
        selection = self.tree.selection()
        path = self.tree.identify_row(event.y) if event is not None and event.type == tk.EventType.ButtonPress else selection[0] if selection else ''
        if path and path in self.entries:
            if self.entries[path]['directory']: self.go(path)
            else: self.set_checked([path])
        return 'break'

    def toggle_highlighted(self, _event=None):
        self.set_checked(self.tree.selection()); return 'break'

    def highlight_all(self, _event=None):
        self.tree.selection_set(self.tree.get_children()); return 'break'

    def toggle_visible(self):
        self.set_checked([item['path'] for item in self.visible()])

    def render_selected(self):
        self.selected_tree.delete(*self.selected_tree.get_children())
        for path in sorted(self.chosen): self.selected_tree.insert('', 'end', iid=path, values=(path,))
        self.selected_title.configure(text=f'已选路径（{len(self.chosen)}）')
        self.summary.set(f'已选 {len(self.chosen)} / {self.LIMIT} 项 · 可跨目录选择')
        self.details.set('选择一项可在此查看完整路径。' if self.chosen else '尚未选择文件或目录。')
        self.update_actions()

    def selected_detail(self, _event=None):
        selection = self.selected_tree.selection()
        self.details.set(selection[0] if len(selection) == 1 else f'选中 {len(selection)} 项，可批量移除。')
        self.update_actions()

    def remove_selected(self):
        self.chosen.difference_update(self.selected_tree.selection())
        self.render_files(); self.render_selected()
        return 'break'

    def clear(self):
        self.chosen.clear(); self.render_files(); self.render_selected()

    def update_actions(self):
        self.up_button.state(['!disabled'] if self.current and not self.loading else ['disabled'])
        for widget in (self.home_button, self.refresh_button): widget.state(['disabled'] if self.loading else ['!disabled'])
        self.apply_button.state(['!disabled'] if self.chosen and not self.loading else ['disabled'])
        self.search_entry.state(['disabled'] if self.loading else ['!disabled'])
        self.previous.state(['!disabled'] if self.page > 1 and not self.loading else ['disabled'])
        self.next.state(['!disabled'] if self.page < self.pages and not self.loading else ['disabled'])
        jump_state = ['!disabled'] if self.pages > 1 and not self.loading else ['disabled']
        self.page_entry.state(jump_state)
        self.jump_button.state(jump_state)
        self.clear_button.state(['!disabled'] if self.chosen else ['disabled'])
        self.remove_button.state(['!disabled'] if self.selected_tree.selection() else ['disabled'])

    def apply(self):
        if not self.chosen or self.loading: return
        if self.on_apply(sorted(self.chosen)) is not False: self.window.close()
