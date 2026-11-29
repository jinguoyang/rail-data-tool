import copy
import dialogs as messagebox
import json
import re
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog
import core
import sorting
from protocol_filters import ProtocolFilters

FIELDS=[('name','名称'),('name_en','英文名'),('unit','单位'),('location','车厢'),('subsystem','子系统'),('remark','备注'),('type','类型'),('byte_offset','字节偏移'),('bit_offset','位偏移'),('endian','字节序'),('length','字节数'),('bit_length','位数'),('scale','倍率'),('bias','偏置')]

def save_protocol(p,path):
    core.validate_protocol(p)
    target=Path(path); temp=target.with_name(target.name+'.tmp')
    with temp.open('x',encoding='utf-8') as out: json.dump(p,out,ensure_ascii=False,indent=2)
    temp.replace(target)

class Editor(tk.Toplevel):
    def __init__(self,parent,protocol,on_saved,on_commit=None):
        super().__init__(parent); self.title('协议配置'); self.geometry('1050x730')
        self.transient(parent.winfo_toplevel()); self.p=copy.deepcopy(protocol); self.on_saved=on_saved; self.on_commit=on_commit
        self.selected=None; self.rows={}; self.dirty=False
        bar=ttk.Frame(self,padding=8); bar.pack(fill='x')
        for text,fn in [('导入 JSON',self.load),('导出 / 保存',self.save),('新增信号',self.add)]: ttk.Button(bar,text=text,command=fn).pack(side='left',padx=4)
        if self.on_commit:
            ttk.Button(bar, text='导入 CSV', command=self.load_csv).pack(side='left', padx=4)
            for text,fn in [('保存版本',self.commit),('新增报文组',self.add_group),('车辆映射',self.vehicle_mapping)]:
                ttk.Button(bar,text=text,command=fn).pack(side='left',padx=4)
        self.search=tk.StringVar(); ttk.Entry(bar,textvariable=self.search,width=18).pack(side='left',padx=8)
        ttk.Button(bar,text='搜索',command=self.refresh).pack(side='left')
        self.name=tk.StringVar(value=self.p.get('name','')); self.version=tk.StringVar(value=self.p.get('version',''))
        meta=ttk.Frame(self,padding=8); meta.pack(fill='x')
        for label,var in [('协议名称',self.name),('版本',self.version)]:
            ttk.Label(meta,text=label).pack(side='left'); ttk.Entry(meta,textvariable=var,width=32).pack(side='left',padx=6)
        self.filters=ProtocolFilters(self,self.refresh); self.filters.pack(fill='x',padx=8)
        self.frequency=self.filters.vars['frequency']; self.freq_box=self.filters.boxes['frequency']
        self.page=0
        pager=ttk.Frame(self); pager.pack(fill='x',padx=8)
        ttk.Button(pager,text='上一页',command=lambda:self.move_page(-1)).pack(side='left')
        ttk.Button(pager,text='下一页',command=lambda:self.move_page(1)).pack(side='left')
        self.page_text=tk.StringVar();ttk.Label(pager,textvariable=self.page_text).pack(side='left',padx=8)
        list_frame=ttk.Frame(self);list_frame.pack(fill='both',expand=True,padx=8)
        self.tree=ttk.Treeview(list_frame,columns=('name','pid','type','off','bit','english','order','location','subsystem','remark'),show='headings',height=11)
        for col,label in [('name','信号名称'),('pid','协议ID'),('type','类型'),('off','字节偏移'),('bit','位偏移'),('english','英文名'),('order','包序号'),('location','车厢'),('subsystem','子系统'),('remark','备注')]: self.tree.heading(col,text=label)
        self.sort_key=None; self.sort_desc=False; self.labels=sorting.setup(self.tree,self.sort_list)
        sy=ttk.Scrollbar(list_frame,orient='vertical',command=self.tree.yview);sx=ttk.Scrollbar(list_frame,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
        self.tree.grid(row=0,column=0,sticky='nsew');sy.grid(row=0,column=1,sticky='ns');sx.grid(row=1,column=0,sticky='ew')
        list_frame.rowconfigure(0,weight=1);list_frame.columnconfigure(0,weight=1)
        for c in self.tree['columns']:self.tree.column(c,width=140,minwidth=60)
        self.tree.bind('<<TreeviewSelect>>',self.select)
        form=ttk.Frame(self,padding=8); form.pack(fill='x'); self.vars={}
        for i,(key,label) in enumerate(FIELDS):
            ttk.Label(form,text=label).grid(row=i//4*2,column=i%4,sticky='w')
            v=tk.StringVar(); self.vars[key]=v
            entry=ttk.Combobox(form,textvariable=v,values=list(core.TYPES)+['ascii','bytes','bits_msb','unsupported'],state='readonly') if key=='type' else ttk.Entry(form,textvariable=v)
            entry.grid(row=i//4*2+1,column=i%4,sticky='ew',padx=(0,10),pady=3)
            form.columnconfigure(i%4,weight=1)
        ttk.Button(form,text='应用信号修改',command=self.apply).grid(row=(len(FIELDS)+3)//4*2,column=0,pady=8)
        self.note=tk.StringVar(value='修改后导出为新协议，再重新建立分析。现有解析脚本保留。')
        ttk.Label(self,textvariable=self.note,wraplength=1000,padding=8).pack(fill='x')
        self.refresh()
    def move_page(self,delta):
        self.page=max(0,self.page+delta);self.refresh()

    def sort_list(self,key):
        self.sort_desc=not self.sort_desc if self.sort_key==key else False
        self.sort_key=key; self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children()); self.rows={}; q=self.search.get().lower(); n=0
        self.filters.populate(self.p.get('messages', []), self.p)
        items=[]
        for m in self.p.get('messages',[]):
            for f in m['signals']:
                try:
                    if not self.filters.accepts(m,f):continue
                except ValueError as e:
                    self.page_text.set(str(e));return
                if q and q not in (f.get('name','')+' '+f.get('name_en','')+' '+f['id']+' '+str(f.get('subsystem',''))+' '+str(f.get('remark',''))).lower(): continue
                items.append((f.get('name') or '未命名信号',m.get('protocol_id',''),f['type'],f['byte_offset'],f.get('bit_offset',0),f.get('name_en',''),m.get('package_order',''),f.get('location',''),f.get('subsystem',''),f.get('remark',''),m,f))
        if self.sort_key:
            items=sorting.ordered(items,list(self.tree['columns']).index(self.sort_key),self.sort_key in ('pid','off','bit','order'),self.sort_desc)
        sorting.headings(self.tree,self.labels,self.sort_key,self.sort_desc)
        self.page=min(self.page,max(0,(len(items)-1)//500))
        self.page_text.set(f'匹配 {len(items):,} 个 · 第 {self.page+1}/{max(1,(len(items)+499)//500)} 页')
        for row in items[self.page*500:(self.page+1)*500]:
            key=str(n); self.rows[key]=(row[-2],row[-1]); n+=1
            self.tree.insert('','end',iid=key,values=row[:-2])
        self.selected=None
    def select(self,e=None):
        ids=self.tree.selection()
        if not ids:return
        self.selected=self.rows[ids[0]]; f=self.selected[1]
        for key,var in self.vars.items(): var.set(str(f.get(key,{'scale':1,'bias':0,'endian':'big'}.get(key,''))))
        self.note.set('解析脚本：'+(f.get('transform_script') or f.get('unavailable_script') or '无'))
    def apply(self):
        if self.selected is None:return
        old=self.selected[1]; new=copy.deepcopy(old)
        try:
            for k,v in self.vars.items():
                text=v.get().strip()
                if not text:
                    new.pop(k,None); continue
                new[k]=int(text) if k in ('byte_offset','bit_offset','length','bit_length') else float(text) if k in ('scale','bias') else text
            if new.get('name') != old.get('name'):
                self.check_signal_name(new.get('name', ''), self.selected[0], old['id'])
            trial=copy.deepcopy(self.p)
            for m in trial['messages']:
                for i,f in enumerate(m['signals']):
                    if f['id']==old['id']: m['signals'][i]=new
            core.validate_protocol(trial)
            old.clear(); old.update(new); self.dirty=True; self.refresh(); self.note.set('已应用。请导出保存协议。')
        except Exception as e: messagebox.showerror('修改无效',str(e),parent=self)
    def load(self):
        path=filedialog.askopenfilename(parent=self,filetypes=[('协议','*.json')])
        if not path:return
        try:
            p=core.load_protocol(path)
            if not self.on_commit:
                self.on_saved(path)
            self.p=p; self.name.set(p.get('name','')); self.version.set(p.get('version','')); self.refresh()
        except Exception as e:messagebox.showerror('导入失败',str(e),parent=self)
    def load_csv(self):
        import protocol_csv

        path = filedialog.askopenfilename(parent=self, filetypes=[('原始信号 CSV', '*.csv')])
        if not path:
            return
        try:
            protocol = protocol_csv.load(path, self.p)
        except (OSError, ValueError) as error:
            messagebox.showerror('CSV 导入失败', str(error), parent=self)
            return
        if self.p.get('messages') and not messagebox.askyesno(
                '确认替换信号定义', '将用 CSV 替换当前草稿的报文组和信号。', parent=self):
            return
        self.p = protocol
        self.page = 0
        self.search.set('')
        self.filters.clear()
        self.dirty = True
        groups = protocol['messages']
        count = sum(len(group['signals']) for group in groups)
        unsupported = len(protocol['unsupported_signal_ids'])
        notes = [f'已导入 {count:,} 条信号、{len(groups)} 个报文组。请核对后保存版本。']
        if unsupported:
            notes.append(f'{unsupported:,} 条信号含未支持的类型或脚本。')
        if not protocol.get('vehicle_mapping'):
            pid = protocol.get('default_protocol_id')
            notes.append(f'本文件只有协议 ID {pid}，未配置车辆映射时用该 ID 解析所选线路。'
                         if pid is not None else '本文件含多个协议 ID，请配置车辆映射。')
        self.note.set(' '.join(notes))

    def save(self):
        name=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', self.name.get().strip()+' '+self.version.get().strip()).strip(' .') or '协议配置'
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.json',filetypes=[('协议','*.json')],initialfile=name+'.json')
        if not path:return
        try:
            self.p['name']=self.name.get(); self.p['version']=self.version.get(); save_protocol(self.p,path)
            if self.on_saved:
                self.on_saved(path)
            self.note.set('已导出协议文件。')
            self.dirty=False
        except Exception as e:messagebox.showerror('保存失败',str(e),parent=self)
    @staticmethod
    def check_signal_name(name, message, exclude=None):
        from workspace import Workspace
        if not name.strip():raise ValueError('请输入信号名称')
        if any(f['id']!=exclude and Workspace.normalized_name(f.get('name',''))==Workspace.normalized_name(name) for f in message['signals']):
            raise ValueError(f'信号名称「{name.strip()}」重复，请使用其他名称。')

    def add(self):
        if not self.p.get('messages'):messagebox.showinfo('新增信号','请先导入具有报文分组的协议',parent=self);return
        m=self.selected[0] if self.selected else self.choose_group()
        if m is None:
            return
        from tkinter import simpledialog
        name=simpledialog.askstring('新增信号','信号名称',parent=self)
        if name is None:return
        try:self.check_signal_name(name,m)
        except ValueError as exc:
            messagebox.showerror('无法新增信号',str(exc),parent=self);return
        f={'id':uuid.uuid4().hex,'name':name.strip(),'type':'u8','byte_offset':0,'bit_offset':0}
        m['signals'].append(f)
        self.page=0
        self.search.set(f['name'])
        self.filters.clear()
        self.refresh()
        if self.tree.exists('0'):
            self.tree.selection_set('0')
            self.select()
        self.dirty=True

    def commit(self):
        try:
            self.p.update(name=self.name.get().strip(),version=self.version.get().strip())
            if self.p.get('source_table') == 'comm_original_signal_new':
                ids = {str(group['protocol_id']) for group in self.p.get('messages', []) if 'protocol_id' in group}
                mappings = self.p.get('vehicle_mapping', {})
                if not mappings and len(ids) > 1:
                    raise ValueError('协议含多个协议 ID，请先配置车辆映射。')
                missing = ids - {str(mapping['protocol_id']) for mapping in mappings.values()}
                if mappings and missing:
                    raise ValueError('以下协议 ID 缺少车辆映射：' + '、'.join(sorted(missing)))
            self.on_commit(self.p)
            self.note.set('协议版本已保存。')
            self.dirty=False
        except Exception as exc:
            messagebox.showerror('保存失败',str(exc),parent=self)

    def add_group(self):
        from tkinter import simpledialog
        protocol_id=simpledialog.askstring('新增报文组','协议 ID',parent=self)
        if protocol_id is None:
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
        self.refresh()
        self.dirty=True

    def choose_group(self):
        from tkinter import simpledialog
        groups=self.p['messages']
        if len(groups)==1:
            return groups[0]
        names=[f'{index}. {item.get("protocol_id","")} / {item["frequency"]} / {item.get("package_order",1)}'
               for index,item in enumerate(groups,1)]
        index=simpledialog.askinteger('选择报文组','\n'.join(names[:35]),minvalue=1,maxvalue=len(groups),parent=self)
        return None if index is None else groups[index-1]

    def vehicle_mapping(self):
        win=tk.Toplevel(self)
        win.title('车辆映射')
        win.transient(self)
        text=tk.Text(win,width=75,height=18)
        text.pack(fill='both',expand=True,padx=8,pady=8)
        import json
        text.insert('1.0',json.dumps(self.p.get('vehicle_mapping',{}),ensure_ascii=False,indent=2))
        def apply():
            try:
                value=json.loads(text.get('1.0','end'))
                if not isinstance(value,dict) or any(not isinstance(v,dict) or
                        not isinstance(v.get('vehicle_code'),str) or
                        not isinstance(v.get('protocol_id'),(str,int)) for v in value.values()):
                    raise ValueError('请使用车辆标识到 vehicle_code、protocol_id 的 JSON 对象')
                self.p['vehicle_mapping']=value
                self.dirty=True
                win.destroy()
            except ValueError as exc:
                messagebox.showerror('车辆映射无效',str(exc),parent=win)
        ttk.Button(win,text='应用车辆映射',command=apply).pack(pady=8)
