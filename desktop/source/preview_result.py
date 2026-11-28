"""Formatted, bounded Parquet preview records and footer metadata."""
from datetime import datetime, timedelta, timezone
import tkinter as tk
from tkinter import ttk, font as tkfont

LIMIT = 20
REASONS = {'MATCHED': '匹配', 'TIME': '时间不符', 'VEHICLE': '车辆不符',
           'TYPE': '类型不符', 'PACKAGE': '包序号不符', 'INVALID': '无法解析', 'UNFILTERED': '未筛选'}


def timestamp(value):
    if value is None:
        return '—'
    try:
        value = int(value)
        date = datetime.fromtimestamp(value / 1000, timezone(timedelta(hours=8)))
        return date.strftime('%Y-%m-%d %H:%M:%S.') + f'{value % 1000:03}'
    except (ValueError, TypeError, OverflowError, OSError):
        return '时间无效'


def amount(value):
    if value is None:
        return '—'
    value = int(value)
    if value < 1024:
        return f'{value:,} B'
    if value < 1024**2:
        return f'{value / 1024:,.1f} KiB'
    return f'{value / 1024**2:,.2f} MiB'


def present(value):
    return '—' if value is None else str(value)


class PreviewResult(ttk.Frame):
    def __init__(self, parent, close):
        super().__init__(parent, padding=10)
        self.records = []
        self.files = []
        self.data = {}
        footer = ttk.Frame(self)
        footer.pack(side='bottom', fill='x', pady=(8, 0))
        ttk.Button(footer, text='关闭', command=close).pack(side='right')
        self.summary = tk.StringVar(master=self)
        self.protocol = tk.StringVar(master=self)
        self.query_text = tk.StringVar(master=self)
        self.scope = tk.StringVar(master=self)
        self.diagnosis = tk.StringVar(master=self)
        for var, style in ((self.summary, 'TLabel'), (self.protocol, 'Note.TLabel'),
                           (self.query_text, 'Note.TLabel'), (self.scope, 'Note.TLabel'), (self.diagnosis, 'TLabel')):
            label = ttk.Label(self, textvariable=var, style=style, wraplength=1100)
            label.pack(fill='x', pady=(0, 4))
            label.bind('<Configure>', lambda event, widget=label: widget.configure(wraplength=max(100, event.width)))
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill='both', expand=True)
        records = ttk.Frame(self.tabs, padding=6)
        metadata = ttk.Frame(self.tabs, padding=6)
        self.tabs.add(records, text='记录（前 20 行）')
        self.tabs.add(metadata, text='Parquet 元数据')
        self.record_reason = tk.StringVar(master=self)
        detail = ttk.Frame(records)
        detail.pack(side='bottom', fill='x', pady=(6, 0))
        detail_bar = ttk.Frame(detail)
        detail_bar.pack(fill='x')
        ttk.Label(detail_bar, textvariable=self.record_reason, wraplength=900).pack(side='left')
        self.raw_button = ttk.Button(detail_bar, text='显示原始报文', command=self.toggle_raw, style='Clear.TButton')
        self.raw_button.pack(side='right')
        self.source = tk.StringVar(master=self)
        ttk.Entry(detail, textvariable=self.source, state='readonly').pack(fill='x', pady=4)
        self.raw = tk.Text(detail, height=3, wrap='char', font=('Consolas', 9), relief='flat', state='disabled')
        self.record_tree = self.table(records, [('index', '序号', 48), ('row', '源行', 60), ('vehicle', '车辆', 80),
            ('time', '报文时间（UTC+08:00）', 205), ('type', '类型 / 周期码', 105), ('order', '包序号', 75),
            ('filter', '匹配结果', 115), ('bytes', '报文字节数', 100), ('source', '源文件', 460)])
        self.record_tree.tag_configure('matched', foreground='#237545')
        self.record_tree.tag_configure('invalid', foreground='#b00020')
        self.record_tree.bind('<<TreeviewSelect>>', self.select_record)
        self.metadata_note = tk.StringVar(master=self)
        ttk.Label(metadata, textvariable=self.metadata_note, style='Note.TLabel', wraplength=1050).pack(fill='x', pady=(0, 4))
        self.file_tree = self.table(metadata, [('source', '源文件', 430), ('bytes', '文件大小', 100),
            ('rows', '总行数', 95), ('sampled', '已试读行数', 100), ('groups', '行组数', 80),
            ('compression', '压缩方式', 130)], height=1, expand=False)
        self.file_tree.bind('<<TreeviewSelect>>', self.select_file)
        self.file_description = tk.StringVar(master=self)
        self.file_path = tk.StringVar(master=self)
        ttk.Entry(metadata, textvariable=self.file_path, state='readonly').pack(fill='x', pady=4)
        ttk.Label(metadata, textvariable=self.file_description, wraplength=1050, style='Note.TLabel').pack(fill='x', pady=(0, 4))
        self.metadata_tabs = ttk.Notebook(metadata)
        self.metadata_tabs.pack(fill='both', expand=True)
        columns = ttk.Frame(self.metadata_tabs)
        groups = ttk.Frame(self.metadata_tabs)
        keys = ttk.Frame(self.metadata_tabs)
        for page, name in ((columns, '字段结构'), (groups, '行组'), (keys, '键值元数据（双击详情）')):
            self.metadata_tabs.add(page, text=name)
        self.column_tree = self.table(columns, [('name', '字段路径', 270), ('physical', '物理类型', 130),
            ('logical', '逻辑类型', 200), ('repetition', '约束', 95), ('definition', '定义层级', 90), ('level', '重复层级', 90)])
        self.group_tree = self.table(groups, [('index', '行组', 75), ('rows', '行数', 125),
            ('bytes', '未压缩大小', 160), ('compressed', '压缩大小', 160)])
        self.key_tree = self.table(keys, [('key', '键', 230), ('value', '值', 700)])
        self.key_tree.bind('<Double-1>', self.view_key)
        self.pack(fill='both', expand=True)

    @staticmethod
    def table(parent, columns, height=8, expand=True):
        frame = ttk.Frame(parent)
        frame.pack(fill='both' if expand else 'x', expand=expand)
        tree = ttk.Treeview(frame, columns=[column[0] for column in columns], show='headings', selectmode='browse', height=height)
        style = ttk.Style(tree)
        body_font = tkfont.Font(root=tree, font=style.lookup('Treeview', 'font'))
        heading_font = tkfont.Font(root=tree, font=style.lookup('Treeview.Heading', 'font'))
        for key, label, width in columns:
            width = max(width, heading_font.measure(label) + 20)
            if key == 'time':
                width = max(width, body_font.measure('2026-11-16 15:12:55.648') + 20)
            tree.heading(key, text=label, anchor='w')
            tree.column(key, width=width, minwidth=min(width, 70), stretch=key == columns[-1][0], anchor='w')
        vertical = ttk.Scrollbar(frame, orient='vertical', command=tree.yview)
        horizontal = ttk.Scrollbar(frame, orient='horizontal', command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky='nsew')
        vertical.grid(row=0, column=1, sticky='ns')
        horizontal.grid(row=1, column=0, sticky='ew')
        frame.columnconfigure(0, weight=1); frame.rowconfigure(0, weight=1)
        return tree

    @staticmethod
    def clear(tree):
        tree.delete(*tree.get_children())

    def render(self, data, query):
        self.data = data
        original = query.get('format') == 'source'
        self.records = (data.get('records') or [])[:LIMIT]
        self.files = data.get('fileMetadata') or []
        self.protocol.set('包头协议：' + str(data.get('protocol') or '未返回'))
        self.summary.set(f'发现 {data.get("files", 0):,} 个文件 · 已试读 {data.get("rows", 0):,} 行 · 匹配 {data.get("matched", 0):,} 行 · 无法解析 {data.get("badRows", 0):,} 行')
        fields = [('报文开始', query.get('start') or '不限'), ('结束（不含）', query.get('end') or '不限')]
        fields.extend((title, '、'.join(map(str, query.get(key) or [])) or '不限') for title, key in [('车辆', 'vehicles'), ('类型', 'types'), ('包序号', 'packages')])
        self.query_text.set('原始 Parquet：仅试读记录，不使用查询条件。' if original else '本次条件：' + ' · '.join(f'{key}：{value}' for key, value in fields))
        if original:
            self.summary.set(f'发现 {data.get("files", 0):,} 个文件 · 已试读 {data.get("rows", 0):,} 行 · 无法解析 {data.get("badRows", 0):,} 行')
        modern = data.get('rowLimit') == LIMIT
        if modern:
            self.scope.set('按路径顺序合计读取前 20 行（含坏记录）；最多检查 3 个文件的元数据。匹配结果仅代表当前样本。')
        else:
            self.scope.set('当前 Agent 返回旧版抽样结果，列表最多展示 20 条；请在连接状态中检查自动升级结果。')
        scan = data.get('scan') or {}
        counts = [(REASONS[reason], scan.get(key, 0) or 0) for reason, key in [('TIME', 'outsideTime'), ('VEHICLE', 'otherVehicle'), ('TYPE', 'otherType'), ('PACKAGE', 'otherPackage')]]
        reasons = ' · '.join(f'{name} {count:,} 行' for name, count in counts if count)
        if original:
            self.diagnosis.set('前 20 行原始记录预览，未进行条件匹配。')
        elif reasons:
            self.diagnosis.set('当前样本未匹配原因：' + reasons)
        elif data.get('badRows'):
            self.diagnosis.set('当前样本存在无法解析的报文，请选择记录查看原因。')
        elif data.get('matched'):
            self.diagnosis.set('当前样本均匹配查询条件。')
        else:
            self.diagnosis.set('没有可用于判断匹配情况的样本。')
        if not self.records and data.get('issues'):
            self.diagnosis.set(str(data['issues'][0]))
        if scan.get('earliest') is not None:
            self.diagnosis.set(self.diagnosis.get() + f' · 样本时间：{timestamp(scan["earliest"])} ～ {timestamp(scan.get("latest"))}')
        self.clear(self.record_tree)
        for index, record in enumerate(self.records):
            reason = record.get('filter')
            self.record_tree.insert('', 'end', iid=str(index), values=(index + 1, present(record.get('row')), present(record.get('vehicle')),
                timestamp(record.get('time')), present(record.get('type')), present(record.get('order')),
                REASONS.get(reason, '未知结果'), present(record.get('bytes')), record.get('source') or '—'),
                tags=('matched' if reason == 'MATCHED' else 'invalid' if reason == 'INVALID' else 'unmatched',))
        self.record_reason.set('选择一条记录查看来源、匹配原因与原始报文预览。')
        self.source.set(''); self.set_text(self.raw, '')
        if self.records:
            self.record_tree.selection_set('0'); self.select_record()
        self.clear(self.file_tree)
        if self.files:
            self.metadata_note.set(f'已取得 {len(self.files)} 个文件的元数据信息；总行数取自 Parquet 页脚，不扫描全部行。')
        elif modern:
            self.metadata_note.set('本次未取得文件元数据。' if data.get('files') else '所选范围没有已完成的 Parquet 文件。')
        else:
            self.metadata_note.set('当前 Agent 未返回 Parquet 元数据，请在连接状态中检查自动升级结果。')
        for index, info in enumerate(self.files):
            self.file_tree.insert('', 'end', iid=str(index), values=(info.get('source') or '—', amount(info.get('bytes')),
                present(info.get('rows')), info.get('sampledRows', 0), len(info.get('rowGroups') or []) if info.get('rows') is not None else '—', ' / '.join(info.get('compression') or []) or '—'))
        for tree in (self.column_tree, self.group_tree, self.key_tree):
            self.clear(tree)
        self.file_path.set(''); self.file_description.set('')
        if self.files:
            self.file_tree.selection_set('0'); self.select_file()
        self.tabs.select(0)

    @staticmethod
    def set_text(widget, value):
        widget.configure(state='normal'); widget.delete('1.0', 'end'); widget.insert('1.0', value); widget.configure(state='disabled')

    def toggle_raw(self):
        if self.raw.winfo_manager():
            self.raw.pack_forget()
            self.raw_button.configure(text='显示原始报文')
        else:
            self.raw.pack(fill='x')
            self.raw_button.configure(text='收起原始报文')

    def select_record(self, _event=None):
        selected = self.record_tree.selection()
        if not selected:
            return
        record = self.records[int(selected[0])]
        reason = REASONS.get(record.get('filter'), '未知结果')
        self.record_reason.set('匹配结果：' + reason + (' · ' + str(record['error']) if record.get('error') else ''))
        self.source.set(record.get('source') or '')
        preview = record.get('dataPreview')
        if preview is None:
            value = '未返回原始报文预览。'
        else:
            value = '原始报文（十六进制）：' + ' '.join(preview[i:i + 2] for i in range(0, len(preview), 2))
            if record.get('dataTruncated'):
                value += ' …（仅展示前 128 字节）'
        self.set_text(self.raw, value)

    def select_file(self, _event=None):
        selected = self.file_tree.selection()
        if not selected:
            return
        info = self.files[int(selected[0])]
        self.file_path.set(info.get('source') or '')
        self.file_description.set(f'修改时间：{timestamp(info.get("modified"))} · 写入工具：{info.get("createdBy") or "未记录"}' + (f' · {info["note"]}' if info.get('note') else ''))
        for tree in (self.column_tree, self.group_tree, self.key_tree):
            self.clear(tree)
        for index, column in enumerate(info.get('columns') or []):
            self.column_tree.insert('', 'end', values=(column.get('name'), column.get('physicalType'), column.get('logicalType') or '—',
                {'REQUIRED': '必填', 'OPTIONAL': '可空', 'REPEATED': '可重复'}.get(column.get('repetition'), column.get('repetition')),
                present(column.get('definitionLevel')), present(column.get('repetitionLevel'))))
        for group in info.get('rowGroups') or []:
            self.group_tree.insert('', 'end', values=(group.get('index'), present(group.get('rows')), amount(group.get('bytes')), amount(group.get('compressedBytes'))))
        self._key_values = list((info.get('keyValues') or {}).items())
        for index, (key, value) in enumerate(self._key_values):
            self.key_tree.insert('', 'end', iid=str(index), values=(key, str(value)[:512]))

    def view_key(self, _event=None):
        selected = self.key_tree.selection()
        if selected:
            import dialogs
            key, value = self._key_values[int(selected[0])]
            return dialogs.text_window(self, '键值元数据', f'{key}\n\n{value}')
