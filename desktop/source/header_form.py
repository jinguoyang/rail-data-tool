"""Default form editor; JSON is an explicit advanced interchange view."""
from copy import deepcopy
import json
import tkinter as tk
from tkinter import ttk
import dialogs
from notebook_tabs import Notebook
from header_rules import DEFAULTS,ENCODINGS,FIELDS,LABELS,RuleModel,validate_rule,parse_sample,simplify_rule

ENCODING_NAMES={'unsigned':'无符号整数','signed':'有符号整数','':'不使用','constant':'固定值','ascii':'ASCII 文本','asciiMap':'ASCII 映射','u8':'无符号 8 位','i8':'有符号 8 位',
'u8x100':'单字节 ×100','u16be':'无符号 16 位 · 大端','u16le':'无符号 16 位 · 小端','i16be':'有符号 16 位 · 大端',
'split100':'双字节：高位 ×100 + 低位','decimalPair':'双字节十进制拼接','u24be':'无符号 24 位 · 大端',
'u32be':'无符号 32 位 · 大端','u32le':'无符号 32 位 · 小端','i32be':'有符号 32 位 · 大端','i64be':'有符号 64 位 · 大端','i64le':'有符号 64 位 · 小端'}
TIME_NAMES={'calendar':'年月日时分秒（年从 2000 起，UTC+08:00）','epochSeconds':'Unix 秒','epochSecondsMinus8':'Unix 秒（-8小时修正）','epochMillis':'Unix 毫秒'}


class HeaderRuleForm(ttk.Frame):
    def __init__(self,parent,rule,*,read_only=False):
        super().__init__(parent)
        self.read_only = read_only
        self.model=RuleModel(rule)
        self.variables={};self.rows={};self.mappings={};self.original={}
        self.global_widgets = []
        self.tabs=Notebook(self)
        self.tabs.pack(fill='both',expand=True)
        form=ttk.Frame(self.tabs,padding=8)
        advanced=ttk.Frame(self.tabs,padding=8)
        self.tabs.add(form,text='协议头表单')
        self.tabs.add(advanced,text='高级 JSON')
        base=ttk.LabelFrame(form,text='报文识别与时间',padding=8)
        base.pack(fill='x')
        properties=[('marker','起始标志（十六进制，可空）'),('timeKind','时间表示')]
        for row,(key,label) in enumerate(properties):
            ttk.Label(base,text=label).grid(row=row,column=0,sticky='w',padx=4,pady=3)
            var=tk.StringVar();self.variables[key]=var
            entry=ttk.Combobox(base,textvariable=var,values=list(TIME_NAMES.values()),state='readonly') if key=='timeKind' else ttk.Entry(base,textvariable=var)
            entry.grid(row=row,column=1,sticky='ew',padx=4,pady=3)
            self.global_widgets.append(entry)
            if key=='timeKind': entry.bind('<<ComboboxSelected>>',lambda event:self.update_states())
        base.columnconfigure(1,weight=1)
        fieldbox=ttk.LabelFrame(form,text='字段位置（从整条报文起点计数，首字节为 0）',padding=8)
        fieldbox.pack(fill='x',pady=8)
        for col,label in enumerate(('字段','编码 / 取值方式','偏移（字节）','文本字节数','固定值','位宽（bit）','字节序','映射')):
            ttk.Label(fieldbox,text=label).grid(row=0,column=col,sticky='w',padx=4)
        for row,key in enumerate(FIELDS,1):
            ttk.Label(fieldbox,text=LABELS[key]).grid(row=row,column=0,sticky='w',padx=4)
            variables={};widgets={}
            encodings=['','constant','ascii','asciiMap','unsigned','signed','u8x100','split100','decimalPair'] if key=='millis' else ['constant','ascii','asciiMap','unsigned','signed','u8x100','split100','decimalPair']
            for col,prop in enumerate(('encoding','offset','length','value'),1):
                var=tk.StringVar();variables[prop]=var
                widget=ttk.Combobox(fieldbox,textvariable=var,values=[ENCODING_NAMES[e] for e in encodings],state='readonly',width=16) if prop=='encoding' else ttk.Entry(fieldbox,textvariable=var,width=7)
                widget.grid(row=row,column=col,padx=4,pady=4,sticky='ew')
                widgets[prop]=widget
                if prop=='encoding': widget.bind('<<ComboboxSelected>>',lambda event:self.update_states())
            for col,prop,choices in ((5,'bits',('8','16','24','32','64')),(6,'endian',('大端','小端'))):
                var=tk.StringVar(value='8' if prop=='bits' else '大端');variables[prop]=var
                widget=ttk.Combobox(fieldbox,textvariable=var,values=choices,state='readonly',width=5)
                widget.grid(row=row,column=col,padx=3,pady=4);widgets[prop]=widget
                widget.bind('<<ComboboxSelected>>',lambda event:self.update_states())
            mapping=ttk.Button(fieldbox,text='查看映射' if read_only else '编辑映射',
                               command=lambda key=key:self.edit_mapping(key))
            mapping.grid(row=row,column=7,padx=4,pady=4)
            widgets['mapping']=mapping
            self.rows[key]=(variables,widgets)
        ttk.Label(form,text='整数用位宽（16 bit＝2 字节），ASCII/映射用文本字节数；日历时间固定读取 6 字节。').pack(anchor='w')
        self.layout_enabled=tk.BooleanVar(value=False)
        layout_check = ttk.Checkbutton(form,text='配置完整报文结构（用于新桌面协议；不从最小长度推断载荷位置）',variable=self.layout_enabled)
        layout_check.pack(anchor='w',pady=(10,4))
        self.global_widgets.append(layout_check)
        packet=ttk.LabelFrame(form,text='报文边界与项目编码',padding=8);packet.pack(fill='x')
        self.packet_panel=packet;self.layout_widgets={}
        self.layout_vars={}
        specs=[('payloadStart','载荷起点（字节）',''),('tailLength','包尾总长度（字节）','0'),
               ('tailMarker','包尾标志（十六进制，可空）',''),('lengthOffset','长度字段偏移（可空）',''),
               ('lengthEncoding','长度字段编码','无符号整数'),('lengthBits','长度字段位宽','16'),('lengthEndian','长度字段字节序','大端'),('lengthKind','长度表示','载荷长度'),
               ('lengthAdjustment','长度值修正（字节）','0'),('projectOffset','项目编码偏移（可空）',''),('projectLength','项目编码长度','6'),
               ('frequencyEncoding','周期编码来源','复用报文类型'),('frequencyBits','周期字段位宽','8'),('frequencyEndian','周期字段字节序','大端'),('frequencyOffset','周期编码偏移','0'),('frequencyValue','周期编码固定值','0')]
        for row,(key,label,default) in enumerate(specs):
            ttk.Label(packet,text=label).grid(row=row,column=0,sticky='w',padx=4,pady=2)
            var=tk.StringVar(value=default);self.layout_vars[key]=var
            choices=('无符号整数',) if key=='lengthEncoding' else ('8','16','24','32') if key in ('lengthBits','frequencyBits') else ('大端','小端') if key in ('lengthEndian','frequencyEndian') else ('载荷长度','整包长度') if key=='lengthKind' else ('复用报文类型','固定值','无符号整数') if key=='frequencyEncoding' else None
            entry=ttk.Combobox(packet,textvariable=var,values=choices,state='readonly') if choices else ttk.Entry(packet,textvariable=var)
            entry.grid(row=row,column=1,sticky='ew',padx=4,pady=2)
            self.layout_widgets[key]=entry
        packet.columnconfigure(1,weight=1)
        ttk.Label(packet,text='payload＝载荷长度，packet＝整包长度；未配置长度字段时一条 Parquet 记录视为一包。',wraplength=700).grid(row=len(specs),columnspan=2,sticky='w')

        self.compatibility=tk.StringVar()
        self.compatibility_label=ttk.Label(form,textvariable=self.compatibility,wraplength=780)
        self.compatibility_label.pack(anchor='w',pady=6)
        self.sample_result=tk.StringVar()
        if not read_only:
            ttk.Label(form,text='原始报文样例（十六进制）').pack(anchor='w',pady=(6,0))
            self.sample=tk.Text(form,height=3,wrap='word')
            self.sample.pack(fill='x',pady=(6,3))
            actions=ttk.Frame(form);actions.pack(fill='x')
            ttk.Button(actions,text='验证十六进制样例',command=self.verify_sample).pack(side='left')
            ttk.Label(actions,textvariable=self.sample_result,wraplength=640).pack(side='left',padx=8)
            ttk.Label(advanced,text='JSON 修改需应用并校验后才会回填表单；切换页面不会自动覆盖。').pack(anchor='w')
        frame=ttk.Frame(advanced);frame.pack(fill='both',expand=True)
        self.json=tk.Text(frame,wrap='none',undo=True,height=15)
        scroll=ttk.Scrollbar(frame,command=self.json.yview)
        self.json.configure(yscrollcommand=scroll.set)
        self.json.pack(side='left',fill='both',expand=True);scroll.pack(side='right',fill='y')
        if not read_only:
            bar=ttk.Frame(advanced);bar.pack(fill='x')
            ttk.Button(bar,text='从表单生成 JSON',command=self.show_json).pack(side='left')
            ttk.Button(bar,text='应用并校验 JSON',command=self.apply_json).pack(side='left',padx=6)
        self.layout_enabled.trace_add('write',lambda *args:self.update_layout_states())
        for key in ('lengthOffset','projectOffset','frequencyEncoding','lengthBits','frequencyBits'):
            self.layout_vars[key].trace_add('write',lambda *args:self.update_layout_states())
        self.set_rule(rule)
        self.update_layout_states()
        if not read_only:
            self.tabs.bind('<<NotebookTabChanged>>',lambda event:self.show_json() if self.tabs.index(self.tabs.select())==1 and not self.json.edit_modified() else None)

    def display_definition(self, rule, layout):
        self.set_layout(layout)
        widgets = self.global_widgets + list(self.layout_widgets.values())
        for key, (_, row) in self.rows.items():
            widgets.extend(widget for name, widget in row.items() if name != 'mapping')
            row['mapping'].state(['!disabled'] if self.mappings[key] else ['disabled'])
        for widget in widgets:
            widget.state(['disabled'] if isinstance(widget, (ttk.Combobox, ttk.Checkbutton)) else ['readonly'])
        if layout:
            self.json.delete('1.0', 'end')
            self.json.insert('1.0', json.dumps(dict(rule=rule, layout=layout), ensure_ascii=False, indent=2))
        self.json.configure(state='disabled')

    def set_rule(self,rule):
        validate_rule(rule)
        adjustment = rule.get('adjustmentSeconds', 0)
        kind = rule.get('timeKind', 'epochSeconds')
        supported = not adjustment or (adjustment == -28800 and kind == 'epochSeconds')
        if not self.read_only and not supported:
            raise ValueError('当前表单仅支持 Unix 秒的 -8 小时修正；请先核对该旧规则的其他时间修正。')
        self.model=RuleModel(rule)
        self.original=deepcopy(rule)
        for key,var in self.variables.items():
            value=rule.get(key,DEFAULTS[key])
            if key == 'timeKind':
                value = TIME_NAMES['epochSecondsMinus8' if supported and adjustment else kind]
                if not supported:
                    value += f'（修正 {adjustment:+d} 秒）'
            var.set(value)
        for key,(variables,widgets) in self.rows.items():
            entry=rule.get(key) or {}
            self.mappings[key]=deepcopy(entry.get('mapping',{}))
            encoding=entry.get('encoding','')
            numeric=encoding.startswith(('u','i')) and encoding not in ('u8x100',)
            for prop,var in variables.items():
                if prop=='encoding':var.set(ENCODING_NAMES['unsigned' if encoding.startswith('u') else 'signed'] if numeric else ENCODING_NAMES.get(encoding,''))
                elif prop=='bits':var.set(''.join(c for c in encoding if c.isdigit()) if numeric else '8')
                elif prop=='endian':var.set('小端' if encoding.endswith('le') else '大端')
                else:var.set(entry.get(prop,''))
        self.json.delete('1.0','end');self.json.insert('1.0',json.dumps(rule,ensure_ascii=False,indent=2))
        self.json.edit_modified(False)
        self.sample_result.set('')
        self.update_states()

    def encoding(self,key):
        variables=self.rows[key][0]
        name=variables['encoding'].get()
        if name in (ENCODING_NAMES['unsigned'],ENCODING_NAMES['signed']):
            bits=int(variables['bits'].get());signed=name==ENCODING_NAMES['signed']
            return ('i' if signed else 'u')+str(bits)+('' if bits==8 else 'le' if variables['endian'].get()=='小端' else 'be')
        return next((code for code,label in ENCODING_NAMES.items() if label==name),'')

    def update_states(self):
        for key,(variables,widgets) in self.rows.items():
            encoding=self.encoding(key)
            numeric=variables['encoding'].get() in (ENCODING_NAMES['unsigned'],ENCODING_NAMES['signed'])
            widgets['bits'].state(['!disabled'] if numeric and not (key=='time' and self.variables['timeKind'].get()==TIME_NAMES['calendar']) else ['disabled'])
            widgets['endian'].state(['!disabled'] if numeric and int(variables['bits'].get())>8 and not (key=='time' and self.variables['timeKind'].get()==TIME_NAMES['calendar']) else ['disabled'])
            if key=='millis' and self.variables['timeKind'].get()==TIME_NAMES['epochMillis']:
                for widget in widgets.values():widget.state(['disabled'])
                continue
            widgets['encoding'].state(['!disabled','readonly'])
            calendar=key=='time' and self.variables['timeKind'].get()==TIME_NAMES['calendar']
            for prop in ('offset','length','value','mapping'):
                enabled=bool(encoding) and ((prop=='offset' and encoding!='constant') or
                    (prop=='length' and encoding in ('ascii','asciiMap') and not calendar) or
                    (prop=='value' and encoding=='constant') or (prop=='mapping' and encoding=='asciiMap'))
                widgets[prop].state(['!disabled'] if enabled else ['disabled'])

    def get_rule(self):
        if self.json.edit_modified(): raise ValueError('高级 JSON 尚未应用，请先点击“应用并校验 JSON”，或从表单重新生成')
        globals={}
        for key,var in self.variables.items():
            value=var.get().strip()
            globals[key]=next(k for k,v in TIME_NAMES.items() if v==value) if key=='timeKind' else value if key=='marker' else int(value)
        corrected=globals['timeKind']=='epochSecondsMinus8'
        globals['timeKind']='epochSeconds' if corrected else globals['timeKind']
        globals['adjustmentSeconds']=-28800 if corrected else 0
        rows={}
        for key,(variables,widgets) in self.rows.items():
            encoding=self.encoding(key)
            if encoding=='': rows[key]=None;continue
            if encoding is None: raise ValueError(LABELS[key]+'编码未选择')
            original=self.original.get(key) or {}
            if encoding==original.get('encoding'):
                entry=deepcopy(original)
            else: entry={'encoding':encoding}
            entry['encoding']=encoding
            for prop in ('offset','length','value'):
                raw=variables[prop].get().strip()
                if raw: entry[prop]=int(raw)
                else: entry.pop(prop,None)
            if encoding!=original.get('encoding'):
                if encoding not in ('ascii','asciiMap'): entry.pop('length',None)
                if encoding!='constant': entry.pop('value',None)
                else: entry['offset']=0
            if encoding=='asciiMap': entry['mapping']=deepcopy(self.mappings[key])
            else: entry.pop('mapping',None)
            rows[key]=entry
        if globals['timeKind']=='epochMillis':rows['millis']=None
        return simplify_rule(self.model.export(globals,rows))

    def show_json(self):
        # Explicitly replace un-applied JSON with the form when requested.
        was_modified=self.json.edit_modified()
        self.json.edit_modified(False)
        try:
            rule=self.get_rule()
            self.json.delete('1.0','end');self.json.insert('1.0',json.dumps(dict(rule=rule,layout=self.get_layout()) if self.layout_enabled.get() else rule,ensure_ascii=False,indent=2))
            self.json.edit_modified(False)
        except (ValueError,StopIteration) as error:
            self.json.edit_modified(was_modified)
            dialogs.showerror('字段无效',str(error),parent=self)

    def apply_json(self):
        try:
            value=json.loads(self.json.get('1.0','end'))
            rule=value.get('rule') if isinstance(value,dict) and 'rule' in value else value
            layout=value.get('layout') if isinstance(value,dict) and 'rule' in value else None
            if layout is not None:
                from packet_layout import validate_layout
                validate_layout(layout)
            self.set_rule(rule)
            self.set_layout(layout)
            self.tabs.select(0)
        except ValueError as error: dialogs.showerror('JSON 无效',str(error),parent=self)

    def update_layout_states(self):
        enabled=self.layout_enabled.get()
        if enabled and not self.packet_panel.winfo_manager():
            self.packet_panel.pack(fill='x',before=self.compatibility_label,pady=8)
        elif not enabled:self.packet_panel.pack_forget()
        for key,widget in self.layout_widgets.items():
            active=enabled
            if key in ('lengthEncoding','lengthBits','lengthEndian','lengthKind','lengthAdjustment'):active=active and bool(self.layout_vars['lengthOffset'].get().strip())
            if key=='lengthEndian':active=active and self.layout_vars['lengthBits'].get()!='8'
            if key in ('frequencyBits','frequencyEndian'):active=active and self.layout_vars['frequencyEncoding'].get()=='无符号整数'
            if key=='frequencyEndian':active=active and self.layout_vars['frequencyBits'].get()!='8'
            if key=='projectLength':active=active and bool(self.layout_vars['projectOffset'].get().strip())
            if key=='frequencyOffset':active=active and self.layout_vars['frequencyEncoding'].get() not in ('固定值','复用报文类型')
            if key=='frequencyValue':active=active and self.layout_vars['frequencyEncoding'].get()=='固定值'
            widget.state(['!disabled'] if active else ['disabled'])

    def set_layout(self,layout):
        layout=layout or {}
        self.layout_enabled.set(bool(layout))
        values=dict(payloadStart=layout.get('payloadStart',''),tailLength=layout.get('tailLength',0),tailMarker=layout.get('tailMarker',''),
                    lengthOffset=layout.get('length',{}).get('offset',''),lengthEncoding='无符号整数',lengthBits=''.join(c for c in layout.get('length',{}).get('encoding','u16be') if c.isdigit()),lengthEndian='小端' if layout.get('length',{}).get('encoding','').endswith('le') else '大端',
                    lengthKind='载荷长度' if layout.get('lengthKind','payload')=='payload' else '整包长度',lengthAdjustment=layout.get('lengthAdjustment',0),
                    projectOffset=layout.get('project',{}).get('offset',''),projectLength=layout.get('project',{}).get('length',6),
                    frequencyEncoding=('固定值' if layout['frequency']['encoding']=='constant' else '无符号整数') if layout.get('frequency') else '复用报文类型',frequencyBits=''.join(c for c in layout.get('frequency',{}).get('encoding','u8') if c.isdigit()) or '8',frequencyEndian='小端' if layout.get('frequency',{}).get('encoding','').endswith('le') else '大端',frequencyOffset=layout.get('frequency',{}).get('offset',0),frequencyValue=layout.get('frequency',{}).get('value',0))
        for key,value in values.items():self.layout_vars[key].set(value)

    def get_layout(self):
        if not self.layout_enabled.get():return None
        from packet_layout import validate_layout
        v={key:var.get().strip() for key,var in self.layout_vars.items()}
        layout=dict(payloadStart=int(v['payloadStart']),tailLength=int(v['tailLength']),tailMarker=v['tailMarker'],lengthAdjustment=int(v['lengthAdjustment']))
        wire=lambda bits,endian:'u'+bits+('' if bits=='8' else 'le' if endian=='小端' else 'be')
        if v['lengthOffset']:
            layout.update(length=dict(offset=int(v['lengthOffset']),encoding=wire(v['lengthBits'],v['lengthEndian'])),lengthKind='payload' if v['lengthKind']=='载荷长度' else 'packet')
        if v['projectOffset']:
            layout['project']=dict(encoding='ascii',offset=int(v['projectOffset']),length=int(v['projectLength']))
        if v['frequencyEncoding']!='复用报文类型':
            layout['frequency']=dict(encoding='constant',value=int(v['frequencyValue'])) if v['frequencyEncoding']=='固定值' else dict(encoding=wire(v['frequencyBits'],v['frequencyEndian']),offset=int(v['frequencyOffset']))
        return validate_layout(layout)

    def edit_mapping(self,key):
        win=tk.Toplevel(self);win.title('ASCII 映射');win.transient(self.winfo_toplevel());win.geometry('520x360')
        tree=ttk.Treeview(win,columns=('raw','value'),show='headings')
        tree.heading('raw',text='原始文本');tree.heading('value',text='映射数值')
        tree.pack(fill='both',expand=True,padx=8,pady=8)
        for raw,value in self.mappings[key].items(): tree.insert('','end',values=(raw,value))
        if self.read_only:
            ttk.Button(win, text='关闭', command=win.destroy).pack(pady=(0, 8))
            win.bind('<Escape>', lambda _event: win.destroy())
            return
        bar=ttk.Frame(win);bar.pack(fill='x',padx=8)
        raw=tk.StringVar();value=tk.StringVar()
        ttk.Entry(bar,textvariable=raw,width=18).pack(side='left');ttk.Entry(bar,textvariable=value,width=12).pack(side='left',padx=5)
        def add():
            try:
                number=int(value.get())
                if not raw.get().strip() or not 0<=number<=0xffffff: raise ValueError('请输入原始文本和有效映射数值')
                for row in tree.get_children():
                    if tree.item(row,'values')[0]==raw.get().strip(): tree.delete(row)
                tree.insert('','end',values=(raw.get().strip(),number))
            except ValueError as error: dialogs.showerror('映射无效',str(error),parent=win)
        ttk.Button(bar,text='添加 / 更新',command=add).pack(side='left')
        ttk.Button(bar,text='删除',command=lambda:[tree.delete(row) for row in tree.selection()]).pack(side='left')
        def apply():
            self.mappings[key]={tree.item(row,'values')[0]:int(tree.item(row,'values')[1]) for row in tree.get_children()}
            self.event_generate('<<HeaderChanged>>')
            win.destroy()
        ttk.Button(win,text='应用',command=apply).pack(pady=8)

    def verify_sample(self):
        try:
            rule=self.get_rule();raw=bytes.fromhex(self.sample.get('1.0','end'))
            result=parse_sample(rule,raw)
            if self.layout_enabled.get():
                from packet_layout import parse
                parse(raw,dict(id='sample',rule=rule,layout=self.get_layout()))
            self.sample_result.set(f"车号 {result['vehicle']} · 时间 {result['time']} · 类型 {result['type']} · 包序号 {result['order']}")
        except (ValueError,OverflowError,IndexError) as error:
            self.sample_result.set('样例未通过：'+str(error))


def view_definition(parent, header):
    win = tk.Toplevel(parent)
    win.title('查看协议头')
    win.transient(parent.winfo_toplevel())
    win.geometry(f'{min(1020, win.winfo_screenwidth()-48)}x{min(700, win.winfo_screenheight()-90)}')
    win.bind('<Escape>', lambda _event: win.destroy())

    meta = ttk.Frame(win, padding=(12, 8))
    meta.pack(fill='x')
    meta.columnconfigure(1, weight=1)
    for row, (label, value) in enumerate((('协议头名称', header['name']), ('说明', header.get('description', '')))):
        ttk.Label(meta, text=label).grid(row=row, column=0, sticky='w', padx=(0, 8), pady=2)
        entry = ttk.Entry(meta)
        entry.insert(0, value)
        entry.state(['readonly'])
        entry.grid(row=row, column=1, sticky='ew', pady=2)
    actions = ttk.Frame(win, padding=(12, 6))
    actions.pack(side='bottom', fill='x')
    ttk.Button(actions, text='关闭', command=win.destroy).pack(side='right')
    rule = header.get('rule')
    if not rule:
        ttk.Label(win, text='此协议头没有可查看的字段定义。', padding=12).pack(anchor='w')
        return win

    frame = ttk.Frame(win, padding=(10, 0))
    frame.pack(fill='both', expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(0, weight=1)
    canvas = tk.Canvas(frame, highlightthickness=0)
    canvas.grid(row=0, column=0, sticky='nsew')
    vertical = ttk.Scrollbar(frame, command=canvas.yview)
    vertical.grid(row=0, column=1, sticky='ns')
    horizontal = ttk.Scrollbar(frame, orient='horizontal', command=canvas.xview)
    horizontal.grid(row=1, column=0, sticky='ew')
    canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)

    form = HeaderRuleForm(canvas, rule, read_only=True)
    form.display_definition(rule, header.get('layout'))
    item = canvas.create_window((0, 0), window=form, anchor='nw')
    form.bind('<Configure>', lambda _event: canvas.configure(scrollregion=canvas.bbox('all')))
    canvas.bind('<Configure>', lambda event: canvas.itemconfigure(item, width=max(event.width, form.winfo_reqwidth())))
    win.bind('<MouseWheel>', lambda event: canvas.yview_scroll(-int(event.delta / 120), 'units'))
    return win
