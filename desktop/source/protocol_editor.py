import copy
import dialogs as messagebox
import json
import re
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, simpledialog, messagebox as tk_messagebox
import core
import sorting
from protocol_filters import ProtocolFilters
from ui_commands import bind_action, menu_button

FIELDS = [('name', '中文名'), ('name_en', '英文名'), ('package_order', '包序号'), ('remark', '备注'),
          ('location', '车厢'), ('subsystem', '子系统'), ('type', '类型'), ('byte_offset', '字节偏移'),
          ('bit_offset', '位偏移'), ('endian', '字节序'), ('length', '字节数'), ('bit_length', '位数'),
          ('scale', '倍率'), ('bias', '偏移')]

def save_protocol(p,path):
    core.validate_protocol(p)
    target=Path(path); temp=target.with_name(target.name+'.tmp')
    with temp.open('x',encoding='utf-8') as out: json.dump(p,out,ensure_ascii=False,indent=2)
    temp.replace(target)

class Editor(tk.Toplevel):
    def __init__(self,parent,protocol,on_saved,on_commit=None,*,header=None,metadata=None):
        super().__init__(parent)
        self.withdraw()
        self._center_scheduled = True
        self.title('协议配置')
        self.transient(parent.winfo_toplevel())
        self.p = copy.deepcopy(protocol)
        self.on_saved, self.on_commit = on_saved, on_commit
        self.selected = self.target_group = self.preferred_group = None
        self.draft = self.dirty = False
        self.rows = {}
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)
        ttk.Style(self).configure('Protocol.TButton', padding=(8, 3))

        def toolbar(row):
            frame = ttk.Frame(self)
            frame.grid(row=row, column=0, sticky='ew', padx=10, pady=(4, 0))
            return frame

        def action(parent, text, command, side='left'):
            widget = ttk.Button(parent, text=text, command=command, style='Protocol.TButton')
            widget.pack(side=side, padx=(0, 5))
            return widget

        files = toolbar(0)
        action(files, '导入', self.load)
        action(files, '导出', self.save)
        if on_commit:
            action(files, '保存', self.commit)
        self.search = tk.StringVar()

        self.name = tk.StringVar(value=self.p.get('name', ''))
        self.version = tk.StringVar(value=self.p.get('version', ''))
        meta = toolbar(1)
        self.meta_entries = {}
        for column, (label, key, var) in enumerate(
                [('协议名称', 'name', self.name), ('版本', 'version', self.version)]):
            ttk.Label(meta, text=label).grid(row=0, column=2*column, sticky='w', padx=(0, 5))
            entry = ttk.Entry(meta, textvariable=var, width=18)
            entry.grid(row=0, column=2*column+1, sticky='ew', padx=(0, 10))
            meta.columnconfigure(2*column+1, weight=1)
            self.meta_entries[key] = entry
        self.metadata_text = tk.StringVar()
        if header is not None:
            details = ttk.Frame(meta)
            details.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(4, 0))
            details.columnconfigure((0, 1), weight=1, uniform='protocol_details')
            ttk.Label(details, textvariable=self.metadata_text).grid(row=0, column=0, sticky='w')
            header_details = ttk.Frame(details)
            header_details.grid(row=0, column=1, sticky='ew', padx=(8, 0))
            ttk.Button(header_details, text='查看协议头', style='Protocol.TButton',
                       command=lambda: self.show_header(header)).pack(side='right')
            ttk.Label(header_details, text='协议头').pack(side='left', padx=(0, 5))
            ttk.Label(header_details, text=header['name'], width=1).pack(side='left', fill='x', expand=True, padx=(0, 5))
            self.show_metadata(metadata)

        self.filters = ProtocolFilters(self, self.search_signals, keyword=self.search, align_actions_right=True)
        self.filters.boxes['protocol_id'].bind('<<ComboboxSelected>>', self.change_protocol_filter, add='+')
        self.filters.grid(row=2, column=0, sticky='ew', padx=6, pady=(3, 0))
        self.frequency = self.filters.vars['frequency']
        self.freq_box = self.filters.boxes['frequency']

        signal_actions = toolbar(3)
        self.add_button = action(signal_actions, '新增信号', self.add)
        self.delete_button = action(signal_actions, '删除信号', self.delete_signal)
        group_menu, self.group_commands = menu_button(signal_actions, '报文组',
            [('选择报文组', self.choose_group), ('新增报文组', self.add_group), ('删除报文组', self.delete_group)])
        group_menu.pack(side='left', padx=(0, 5))

        self.page = 0
        pager = toolbar(4)
        action(pager, '上一页', lambda: self.move_page(-1))
        action(pager, '下一页', lambda: self.move_page(1))
        self.page_text = tk.StringVar()
        ttk.Label(pager, textvariable=self.page_text).pack(side='left', padx=6)
        list_frame = ttk.Frame(self)
        list_frame.grid(row=5, column=0, sticky='nsew', padx=10, pady=(3, 0))
        self.tree=ttk.Treeview(list_frame,columns=('pid','name','english','type','off','bit','order','location','subsystem','remark'),show='headings',selectmode='browse',height=4)
        for col,label in [('pid','协议 ID'),('name','中文名'),('english','英文名'),('type','类型'),('off','字节偏移'),('bit','位偏移'),('order','包序号'),('location','车厢'),('subsystem','子系统'),('remark','备注')]: self.tree.heading(col,text=label)
        self.sort_key=None; self.sort_desc=False; self.labels=sorting.setup(self.tree,self.sort_list)
        sy=ttk.Scrollbar(list_frame,orient='vertical',command=self.tree.yview);sx=ttk.Scrollbar(list_frame,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
        self.tree.grid(row=0,column=0,sticky='nsew');sy.grid(row=0,column=1,sticky='ns');sx.grid(row=1,column=0,sticky='ew')
        list_frame.rowconfigure(0,weight=1);list_frame.columnconfigure(0,weight=1)
        for c in self.tree['columns']:self.tree.column(c,width=140,minwidth=60)
        self.tree.bind('<<TreeviewSelect>>',self.select)

        form = ttk.LabelFrame(self, text='信号属性', padding=(8, 3))
        form.grid(row=6, column=0, sticky='ew', padx=10, pady=(5, 0))
        self.vars, self.entries = {}, {}
        for i, (key, label) in enumerate(FIELDS):
            row, column = divmod(i, 4)
            ttk.Label(form, text=label).grid(row=row*2, column=column, sticky='w')
            var = self.vars[key] = tk.StringVar()
            if key == 'type':
                entry = ttk.Combobox(form, textvariable=var, width=10,
                                     values=list(core.TYPES)+['ascii','bytes','bits_msb','unsupported'])
            else:
                entry = ttk.Entry(form, textvariable=var, width=10)
            self.entries[key] = entry
            entry.grid(row=row*2+1, column=column, sticky='ew', padx=(0, 8), pady=(0, 2))
            form.columnconfigure(column, weight=1, uniform='signal_attributes')
        actions = ttk.Frame(form)
        actions.grid(row=6, column=2, rowspan=2, columnspan=2, sticky='se')
        self.cancel_button = action(actions, '取消', self.cancel_edit, 'right')
        self.apply_button = action(actions, '应用', self.apply, 'right')
        self.note = tk.StringVar(value='选择信号后可编辑，或新增信号。')
        bind_action(self, '<Control-f>', self.filters.keyword_entry.focus_set)
        bind_action(self, '<Control-s>', self.commit if on_commit else self.save)
        bind_action(self, '<Escape>', self.cancel_edit)
        bind_action(self.tree, '<Return>', self.focus_signal)
        bind_action(self.tree, '<KP_Enter>', self.focus_signal)
        bind_action(self.tree, '<Delete>', self.delete_signal)
        for key, entry in self.entries.items():
            if key != 'type':
                bind_action(entry, '<Return>', self.apply)
                bind_action(entry, '<KP_Enter>', self.apply)
        self.protocol('WM_DELETE_WINDOW', self.close_editor)
        ttk.Entry(self, textvariable=self.note, state='readonly', width=1).grid(
            row=7, column=0, sticky='ew', padx=10, pady=(5, 8))
        self.refresh()
        self.fit_window()
        self.deiconify()

    def show_metadata(self, metadata):
        if metadata is None:
            self.metadata_text.set('尚未入库')
            return
        imported = metadata.get('import_date') or '未知'
        edited = (metadata.get('last_edited') or '—').replace('T', ' ')
        self.metadata_text.set(f'首次入库 {imported}  ·  最后编辑 {edited}')

    def show_header(self, header):
        from header_form import view_definition

        window = getattr(self, 'header_window', None)
        if window is not None and window.winfo_exists():
            window.lift()
            window.focus_set()
        else:
            self.header_window = view_definition(self, header)

    def fit_window(self):
        import sys

        self.update_idletasks()
        left, top, right, bottom = 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes
            area = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0):
                left, top, right, bottom = area.left, area.top, area.right, area.bottom
        decoration = round(54 * self.winfo_fpixels('1i') / 96)
        width = min(1180, right-left-16)
        height = min(max(780, self.winfo_reqheight()), bottom-top-decoration)
        # Only the signal table grows or shrinks. The toolbars and form remain visible.
        fixed_height = self.winfo_reqheight() - self.tree.winfo_reqheight()
        self.minsize(min(width, 820), min(height, fixed_height + 75))
        self.geometry(f'{width}x{height}+{left+(right-left-width-12)//2}+{top+(bottom-top-height-decoration)//2}')

    def search_signals(self):
        self.page = 0
        self.refresh()
        if self.has_pending_signal():
            self.note.set('搜索结果已更新。当前信号修改仍保留在属性区。')

    def move_page(self,delta):
        self.page=max(0,self.page+delta);self.refresh()

    def sort_list(self,key):
        self.sort_desc=not self.sort_desc if self.sort_key==key else False
        self.sort_key=key; self.refresh()

    def refresh(self, signal_id=None, *, preserve=True):
        if not preserve or signal_id is not None or self.selected is None:
            self.load_signal(None)
        elif not self.draft:
            signal_id = self.selected[1]['id']
        self.refresh_groups()
        self.tree.delete(*self.tree.get_children()); self.rows={}; q=self.search.get().strip().casefold(); n=0
        self.filters.populate(self.p.get('messages', []), self.p)
        items=[]
        for m in self.p.get('messages',[]):
            for f in m['signals']:
                try:
                    if not self.filters.accepts(m,f):continue
                except ValueError as e:
                    self.page_text.set(str(e));return
                if q and q not in (f.get('name','')+' '+f.get('name_en','')+' '+f['id']+' '+str(f.get('subsystem',''))+' '+str(f.get('remark',''))).casefold(): continue
                items.append((m.get('protocol_id', ''), f.get('name', ''), f.get('name_en', ''), f['type'],
                              f['byte_offset'], f.get('bit_offset', 0), m.get('package_order', ''),
                              f.get('location', ''), f.get('subsystem', ''), f.get('remark', ''), m, f))
        if self.sort_key:
            items=sorting.ordered(items,list(self.tree['columns']).index(self.sort_key),self.sort_key in ('pid','off','bit','order'),self.sort_desc)
        sorting.headings(self.tree,self.labels,self.sort_key,self.sort_desc)
        self.page=min(self.page,max(0,(len(items)-1)//500))
        self.page_text.set(f'匹配 {len(items):,} 个 · 第 {self.page+1}/{max(1,(len(items)+499)//500)} 页')
        for row in items[self.page*500:(self.page+1)*500]:
            key=str(n); self.rows[key]=(row[-2],row[-1]); n+=1
            self.tree.insert('','end',iid=key,values=row[:-2])
            if row[-1]['id'] == signal_id:
                self.tree.selection_set(key)
                self.tree.focus(key)
                self.tree.see(key)
                if self.selected is None:
                    self.load_signal(self.rows[key])
    def refresh_groups(self):
        groups = self.p.get('messages', [])
        if not any(group is self.target_group for group in groups):
            self.target_group = groups[0] if groups else None
        self.update_actions()

    def change_protocol_filter(self, _event=None):
        self.preferred_group = None

    def group_label(self, group):
        return (f'协议 ID {group.get("protocol_id", "—")} / '
                f'{core.frequency_label(self.p, group["frequency"])} / 包 {group.get("package_order", "不限")}')

    def pick_group(self, title, *, initial=None):
        groups = self.p.get('messages', [])
        if not groups:
            return None

        class GroupDialog(simpledialog.Dialog):
            def body(dialog, parent):
                labels = [f'{i} · {self.group_label(group)}' for i, group in enumerate(groups, 1)]
                dialog.box = ttk.Combobox(parent, width=42, values=labels, state='readonly')
                dialog.box.pack(fill='x', padx=8, pady=8)
                if initial is not None:
                    dialog.box.current(next(i for i, group in enumerate(groups) if group is initial))
                return dialog.box

            def buttonbox(dialog):
                bar = ttk.Frame(dialog)
                bar.pack(fill='x', padx=8, pady=(0, 8))
                ttk.Button(bar, text='取消', command=dialog.cancel).pack(side='right')
                confirm = ttk.Button(bar, text='确定', command=dialog.ok,
                                     state='normal' if initial is not None else 'disabled')
                confirm.pack(side='right', padx=6)
                dialog.box.bind('<<ComboboxSelected>>', lambda _event: confirm.state(['!disabled']))
                dialog.bind('<Return>', dialog.ok)
                dialog.bind('<Escape>', dialog.cancel)

            def validate(dialog):
                return dialog.box.current() >= 0

            def apply(dialog):
                dialog.result = groups[dialog.box.current()]

        return GroupDialog(self, title).result

    def choose_group(self):
        group = self.pick_group('选择报文组', initial=self.target_group)
        if group is None:
            return
        if group is self.target_group:
            self.preferred_group = group
            return
        pending = self.has_pending_signal()
        if not self.resolve_pending_edit():
            return
        self.target_group = self.preferred_group = group
        self.tree.selection_remove(self.tree.selection())
        self.load_signal(None)
        if pending:
            self.refresh()
        self.note.set('可在所选报文组内新增信号。')

    def update_actions(self):
        enabled = bool(self.selected)
        for key, entry in self.entries.items():
            entry.configure(state=('readonly' if key == 'type' else 'normal') if enabled else 'disabled')
        self.apply_button.state(['!disabled'] if enabled else ['disabled'])
        self.cancel_button.state(['!disabled'] if enabled else ['disabled'])
        self.add_button.state(['!disabled'] if self.target_group else ['disabled'])
        for action in ('选择报文组', '删除报文组'):
            self.group_commands.entryconfigure(action, state='normal' if self.target_group else 'disabled')
        self.delete_button.state(['!disabled'] if enabled and not self.draft else ['disabled'])

    def load_signal(self, selection, *, draft=False):
        self.selected, self.draft = selection, draft
        signal = selection[1] if selection else {}
        defaults = {'scale': 1, 'bias': 0, 'endian': 'big'} if selection else {}
        for key, var in self.vars.items():
            value = selection[0].get(key, '') if selection and key == 'package_order' else signal.get(key, defaults.get(key, ''))
            var.set(str(value))
        self.form_values = tuple(var.get() for var in self.vars.values())
        self.update_actions()

    def select(self, _event=None):
        ids = self.tree.selection()
        selection = self.rows.get(ids[0]) if ids else None
        if not selection or (self.selected and self.selected[1] is selection[1]):
            return
        pending = self.has_pending_signal()
        if not self.resolve_pending_edit():
            previous = next((row for row, item in self.rows.items() if item[1] is self.selected[1]), None)
            self.tree.selection_set(previous or ())
            return
        self.target_group = self.preferred_group = selection[0]
        self.refresh_groups()
        self.load_signal(selection)
        if pending:
            self.refresh()
        field = selection[1]
        self.note.set('解析脚本：' + (field.get('transform_script') or field.get('unavailable_script') or '无'))

    def focus_signal(self):
        self.select()
        if self.selected:
            self.entries['name'].focus_set()

    def apply(self, *, refresh=True):
        if self.selected is None:
            return True
        group, old = self.selected
        new = copy.deepcopy(old)
        new_group = dict(group)
        try:
            for key, var in self.vars.items():
                text = var.get().strip()
                if key == 'package_order':
                    if text != str(group.get('package_order', '')):
                        new_group['package_order'] = self.validate_package_order(group, text)
                    continue
                if not text:
                    new.pop(key, None)
                elif key in ('byte_offset', 'bit_offset', 'length', 'bit_length'):
                    new[key] = int(text)
                elif key in ('scale', 'bias'):
                    new[key] = float(text)
                else:
                    new[key] = text
            if self.draft or new.get('name') != old.get('name'):
                self.check_signal_name(new.get('name', ''), group, old['id'])
            core.validate_protocol({**self.p, 'messages': [{**new_group, 'signals': [new]}]})
        except (ValueError, KeyError) as error:
            messagebox.showerror('修改无效', str(error), parent=self)
            return False
        if new_group.get('package_order') != group.get('package_order'):
            order = new_group['package_order']
            if group['signals'] and not messagebox.askyesno(
                    '修改报文组包序号',
                    f'将「{self.group_label(group)}」的包序号改为 {order}？\n'
                    f'该修改会影响组内全部 {len(group["signals"]):,} 条信号。', parent=self):
                return False
            group['package_order'] = order
        if self.draft:
            group['signals'].append(new)
        else:
            old.clear()
            old.update(new)
        self.dirty = True
        self.load_signal((group, new if self.draft else old))
        if refresh:
            self.refresh(new['id'], preserve=False)
        self.note.set('信号修改已应用。')
        return True

    def validate_package_order(self, group, text):
        try:
            order = int(text)
        except ValueError:
            raise ValueError('包序号须为 0～65535 的整数。') from None
        if not 0 <= order <= 65535:
            raise ValueError('包序号须为 0～65535 的整数。')
        if any(item is not group and str(item.get('protocol_id', '')) == str(group.get('protocol_id', ''))
               and item['frequency'] == group['frequency'] and item.get('package_order') == order
               for item in self.p['messages']):
            raise ValueError('相同协议 ID、频率和包序号的报文组已存在。')
        return order

    def cancel_edit(self):
        if self.selected is None:
            return
        if self.draft:
            self.load_signal(None)
            self.note.set('已取消新增信号。')
        else:
            self.load_signal(self.selected)
            self.note.set('已恢复信号属性。')

    def has_pending_signal(self):
        return self.draft or self.form_values != tuple(var.get() for var in self.vars.values())

    def resolve_pending_edit(self):
        if not self.has_pending_signal():
            return True
        choice = tk_messagebox.askyesnocancel('未应用的信号修改',
            '应用当前信号修改后继续？\n选择“否”会丢弃修改。选择“取消”会留在当前编辑。',
            parent=self)
        if choice is None:
            return False
        if choice:
            return self.apply(refresh=False)
        self.cancel_edit()
        return True

    def close_editor(self):
        if (self.dirty or self.has_pending_signal() or
                self.name.get() != self.p.get('name', '') or self.version.get() != self.p.get('version', '')):
            if not messagebox.askyesno('关闭协议配置', '关闭并放弃未保存的协议修改？', parent=self):
                return
        self.destroy()

    def check_pending_signal(self):
        if self.has_pending_signal():
            self.note.set('请先应用或取消当前信号修改。')
            return False
        return True

    def load(self):
        filetypes = [('协议文件', ('*.json', '*.csv')), ('JSON 协议', '*.json'), ('信号 CSV', '*.csv')]
        if not self.on_commit:
            filetypes = [('JSON 协议', '*.json')]
        path = filedialog.askopenfilename(parent=self, filetypes=filetypes)
        if not path:
            return
        suffix = Path(path).suffix.lower()
        if suffix != '.json' and (suffix != '.csv' or not self.on_commit):
            messagebox.showerror('导入失败', '请选择 JSON 或 CSV 协议文件。' if self.on_commit
                                 else '请选择 JSON 协议文件。', parent=self)
            return
        if not self.resolve_pending_edit():
            return
        if suffix == '.csv':
            self.load_csv(path)
            return
        try:
            p=core.load_protocol(path)
            if not self.on_commit and self.on_saved:
                self.on_saved(path)
            self.p = p
            self.name.set(p.get('name', ''))
            self.version.set(p.get('version', ''))
            self.dirty = bool(self.on_commit)
            self.refresh(preserve=False)
        except Exception as e:messagebox.showerror('导入失败',str(e),parent=self)
    def load_csv(self, path):
        import protocol_csv
        try:
            protocol = protocol_csv.load(path, self.p)
        except (OSError, ValueError) as error:
            messagebox.showerror('CSV 导入失败', str(error), parent=self)
            return
        if self.p.get('messages') and not messagebox.askyesno(
                '确认替换信号定义', '将用 CSV 替换当前草稿的报文组和信号。', parent=self):
            return
        self.p = protocol
        self.load_signal(None)
        self.filters.clear()
        self.dirty = True
        groups = protocol['messages']
        count = sum(len(group['signals']) for group in groups)
        unsupported = len(protocol['unsupported_signal_ids'])
        notes = [f'已导入 {count:,} 条信号、{len(groups)} 个报文组。请核对后保存。']
        if unsupported:
            notes.append(f'{unsupported:,} 条信号含未支持的类型或脚本。')
        if not protocol.get('vehicle_mapping'):
            pid = protocol.get('default_protocol_id')
            notes.append(f'本文件只有协议 ID {pid}，未配置车辆映射时用该 ID 解析所选线路。'
                         if pid is not None else '本文件含多个协议 ID，需要含对应车辆映射的 JSON 协议。')
        self.note.set(' '.join(notes))

    def save(self):
        if not self.check_pending_signal():
            return
        name=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', self.name.get().strip()+' '+self.version.get().strip()).strip(' .') or '协议配置'
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.json',filetypes=[('协议','*.json')],initialfile=name+'.json')
        if not path:return
        try:
            self.p['name']=self.name.get(); self.p['version']=self.version.get(); save_protocol(self.p,path)
            if self.on_saved:
                self.on_saved(path)
            self.note.set('已导出协议文件。')
            if not self.on_commit:
                self.dirty = False
        except Exception as e:messagebox.showerror('导出失败',str(e),parent=self)
    @staticmethod
    def check_signal_name(name, message, exclude=None):
        from workspace import Workspace
        if not name.strip():raise ValueError('请输入信号名称')
        if any(f['id']!=exclude and Workspace.normalized_name(f.get('name',''))==Workspace.normalized_name(name) for f in message['signals']):
            raise ValueError(f'信号名称「{name.strip()}」重复，请使用其他名称。')

    def add(self):
        if self.target_group is None:
            return
        if self.draft:
            self.entries['name'].focus_set()
            return
        if not self.resolve_pending_edit():
            return
        self.tree.selection_remove(self.tree.selection())
        draft = {'id': uuid.uuid4().hex, 'type': 'u8', 'byte_offset': 0, 'bit_offset': 0}
        self.load_signal((self.target_group, draft), draft=True)
        self.note.set('新增信号草稿。请在下方填写名称和属性后点击应用。')
        self.entries['name'].focus_set()

    def remove_unsupported(self, fields):
        if 'unsupported_signal_ids' in self.p:
            removed = {field['id'] for field in fields}
            self.p['unsupported_signal_ids'] = [fid for fid in self.p['unsupported_signal_ids'] if fid not in removed]

    def delete_signal(self):
        if self.selected is None or self.draft:
            return
        group, signal = self.selected
        if messagebox.askyesno('删除信号', f'删除「{signal.get("name") or signal["id"]}」？', parent=self):
            group['signals'].remove(signal)
            self.remove_unsupported([signal])
            self.dirty = True
            self.refresh(preserve=False)
            self.note.set('信号已删除。')

    def delete_group(self):
        groups = self.p.get('messages', [])
        if not groups:
            return
        protocol_id = self.filters.vars['protocol_id'].get()
        initial = next((group for group in groups if group is self.preferred_group), None)
        if initial is None:
            initial = next((group for group in reversed(groups) if str(group.get('protocol_id', '')) == protocol_id),
                           groups[-1])
        group = self.pick_group('选择要删除的报文组', initial=initial)
        if group is None or not self.resolve_pending_edit():
            return
        label = self.group_label(group)
        count = len(group['signals'])
        if messagebox.askyesno('删除报文组', f'删除「{label}」及其中 {count:,} 条信号？', parent=self):
            self.p['messages'] = [item for item in self.p['messages'] if item is not group]
            self.remove_unsupported(group['signals'])
            self.dirty = True
            self.refresh(preserve=False)
            self.note.set('报文组已删除。')

    def commit(self):
        if not self.check_pending_signal():
            return
        for key, var, label in [('name', self.name, '协议名称'), ('version', self.version, '版本')]:
            if not var.get().strip():
                self.note.set(f'请填写{label}。')
                self.meta_entries[key].focus_set()
                return
        try:
            self.p.update(name=self.name.get().strip(),version=self.version.get().strip())
            if self.p.get('source_table') == 'comm_original_signal_new':
                ids = {str(group['protocol_id']) for group in self.p.get('messages', []) if 'protocol_id' in group}
                mappings = self.p.get('vehicle_mapping', {})
                if not mappings and len(ids) > 1:
                    raise ValueError('协议含多个协议 ID，请先导入含对应车辆映射的 JSON 协议，再导入 CSV。')
                missing = ids - {str(mapping['protocol_id']) for mapping in mappings.values()}
                if mappings and missing:
                    raise ValueError('以下协议 ID 缺少车辆映射：' + '、'.join(sorted(missing)))
            metadata = self.on_commit(self.p)
            if metadata is not None:
                self.show_metadata(metadata)
            self.note.set('协议已保存。')
            self.dirty=False
        except Exception as exc:
            messagebox.showerror('保存失败',str(exc),parent=self)

    def add_group(self):
        if not self.resolve_pending_edit():
            return
        from tkinter import simpledialog
        protocol_id=simpledialog.askstring('新增报文组','协议 ID',parent=self)
        if protocol_id is None:
            return
        protocol_id = protocol_id.strip()
        if not protocol_id:
            messagebox.showerror('新增报文组', '请输入协议 ID。', parent=self)
            return
        frequency=simpledialog.askinteger('新增报文组','频率编码',minvalue=0,maxvalue=0xffffff,parent=self)
        if frequency is None:
            return
        order=simpledialog.askinteger('新增报文组','包序号',minvalue=0,maxvalue=65535,parent=self)
        if order is None:
            return
        group=dict(protocol_id=protocol_id,frequency=frequency,package_order=order,signals=[])
        groups=self.p.setdefault('messages',[])
        if any((str(item.get('protocol_id','')),item['frequency'],item.get('package_order',1)) ==
               (protocol_id,frequency,order) for item in groups):
            messagebox.showerror('新增报文组','相同协议 ID、频率和包序号已存在。',parent=self)
            return
        groups.append(group)
        self.target_group = self.preferred_group = group
        self.refresh(preserve=False)
        self.dirty=True
        self.note.set('已新增空报文组，可以继续新增信号。')
