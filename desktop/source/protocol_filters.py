"""Shared filters for protocol catalogue and editor."""
import tkinter as tk
from tkinter import ttk
from core import frequency_ms
from ui_commands import bind_action

class ProtocolFilters(ttk.Frame):
    def __init__(self, parent, on_change, *, keyword=None, align_actions_right=False):
        super().__init__(parent);self.on_change=on_change;self.vars={};self.boxes={}
        self.keyword = keyword
        first=ttk.Frame(self);first.pack(fill='x')
        for i,(key,label,width) in enumerate([('protocol_id','协议ID',8),('frequency','报文周期',15),('package_order','包序号',7),('location','车厢',8),('subsystem','子系统',16)]):
            cell=ttk.Frame(first);cell.grid(row=0,column=i,sticky='ew',padx=4,pady=3);first.columnconfigure(i,weight=1,uniform='protocol_filters')
            ttk.Label(cell,text=label).pack(side='left',padx=(0,4))
            v=tk.StringVar();box=ttk.Combobox(cell,textvariable=v,state='readonly',width=width)
            box.pack(side='left',fill='x',expand=True);box.bind('<<ComboboxSelected>>',lambda e:self.on_change())
            self.vars[key]=v;self.boxes[key]=box
        self.minimum=tk.StringVar();self.maximum=tk.StringVar()
        second=ttk.Frame(self);second.pack(fill='x',pady=3)
        ttk.Label(second,text='字节偏移').pack(side='left',padx=(4,4))
        low = ttk.Entry(second,textvariable=self.minimum,width=9)
        low.pack(side='left')
        ttk.Label(second,text='至').pack(side='left',padx=8)
        high = ttk.Entry(second,textvariable=self.maximum,width=9)
        high.pack(side='left')
        if keyword is not None:
            ttk.Label(second, text='关键词').pack(side='left', padx=(12, 4))
            self.keyword_entry = ttk.Entry(second, textvariable=keyword, width=20)
            self.keyword_entry.pack(side='left')
            for entry in (low, high, self.keyword_entry):
                bind_action(entry, '<Return>', on_change)
                bind_action(entry, '<KP_Enter>', on_change)
        label = '搜索' if keyword is not None else '筛选'
        search = ttk.Button(second, text=label, command=self.on_change)
        clear = ttk.Button(second, text='清空条件', command=self.clear)
        if align_actions_right:
            clear.pack(side='right', padx=4)
            search.pack(side='right', padx=(14, 4))
        else:
            search.pack(side='left', padx=(14, 4))
            clear.pack(side='left', padx=4)

    def clear(self):
        for v in self.vars.values():v.set('全部')
        self.minimum.set('');self.maximum.set('')
        if self.keyword is not None:
            self.keyword.set('')
        self.on_change()

    def populate(self, messages, protocol=None):
        vals={k:set() for k in self.vars}
        for m in messages:
            for k in ('protocol_id','frequency','package_order'):
                v=m.get(k)
                if v is not None:vals[k].add(str(v))
            for f in m.get('signals',[]):
                for k in ('location','subsystem'):
                    v=f.get(k)
                    if v is not None and str(v).strip():vals[k].add(str(v))
        for k,vs in vals.items():
            order=sorted(vs,key=lambda x:(0,int(x)) if x.isdigit() else (1,x.casefold()))
            if k == 'frequency':
                labels = []
                for code in order:
                    period = frequency_ms(protocol or {}, int(code))
                    labels.append(f'{period} ms（编码 {code}）' if period is not None else f'编码 {code}')
                order = labels
            choices=['全部']+order;self.boxes[k]['values']=choices
            if self.vars[k].get() not in choices:self.vars[k].set(order[0] if k in ('frequency','protocol_id') and order else '全部')

    def accepts(self,m,f):
        for k,var in self.vars.items():
            wanted=var.get()
            if not wanted or wanted=='全部':continue
            if k=='frequency':wanted=wanted.split('编码 ')[-1].rstrip('）')
            actual=m.get(k) if k in ('protocol_id','frequency','package_order') else f.get(k)
            if str(actual if actual is not None else '')!=wanted:return False
        try:
            low=int(self.minimum.get()) if self.minimum.get().strip() else None
            high=int(self.maximum.get()) if self.maximum.get().strip() else None
        except ValueError:raise ValueError('字节偏移范围请输入整数')
        if low is not None and high is not None and low>high:raise ValueError('字节偏移起点不能大于终点')
        offset=f.get('byte_offset')
        if (low is not None or high is not None) and not isinstance(offset,int):return False
        return (low is None or offset>=low) and (high is None or offset<=high)
