"""Offline calendar and millisecond time selector; no external dependencies."""
import dialogs as messagebox
import calendar
from datetime import datetime
import tkinter as tk
from tkinter import ttk

class DateTimePicker(ttk.Frame):
    def __init__(self,parent,variable,width=24,on_change=None):
        super().__init__(parent)
        self.variable=variable; self.default=None;self.on_change=on_change
        self.entry=ttk.Entry(self,textvariable=variable,width=width,state='readonly')
        self.entry.pack(side='left')
        self.button=ttk.Button(self,text='选择',width=4,style='Clear.TButton',command=self.open)
        self.button.pack(side='left',padx=(2,6))

    def configure(self,**kwargs):
        state=kwargs.pop('state',None)
        if state:
            self.button.configure(state=state)
            self.entry.configure(state='disabled' if state=='disabled' else 'readonly')
        if kwargs: super().configure(**kwargs)

    def open(self):
        try: value=datetime.fromisoformat(self.variable.get() or self.default or '')
        except ValueError: value=datetime.now()
        win=tk.Toplevel(self);win.title('选择日期和时间');win.transient(self.winfo_toplevel());win.grab_set();win.resizable(False,False)
        year=tk.IntVar(value=value.year);month=tk.IntVar(value=value.month);day=tk.IntVar(value=value.day)
        bar=ttk.Frame(win,padding=10);bar.pack(fill='x')
        for label,var,lo,hi in [('年',year,1,9999),('月',month,1,12)]:
            ttk.Spinbox(bar,textvariable=var,from_=lo,to=hi,width=6,command=lambda:render()).pack(side='left')
            ttk.Label(bar,text=label).pack(side='left',padx=4)
        grid=ttk.Frame(win,padding=10);grid.pack()
        selected=tk.StringVar();ttk.Label(win,textvariable=selected).pack()
        def choose(d):
            day.set(d);render()
        def render(*_):
            try:
                y,m=year.get(),month.get()
                if not 1<=y<=9999 or not 1<=m<=12:return
            except tk.TclError:return
            day.set(min(day.get(),calendar.monthrange(y,m)[1]))
            for child in grid.winfo_children():child.destroy()
            for c,name in enumerate('一二三四五六日'):ttk.Label(grid,text=name,anchor='center').grid(row=0,column=c)
            for r,week in enumerate(calendar.monthcalendar(y,m),1):
                for c,d in enumerate(week):
                    if d:
                        b=ttk.Button(grid,text=f'[{d}]' if d==day.get() else str(d),width=5,command=lambda d=d:choose(d));b.grid(row=r,column=c,padx=1,pady=1)
            selected.set(f'{y:04d}-{m:02d}-{day.get():02d}')
        year.trace_add('write',render);month.trace_add('write',render);render()
        clock=ttk.Frame(win,padding=10);clock.pack()
        self.time_vars=[]
        for label,n,hi,width in [('时',value.hour,23,3),('分',value.minute,59,3),('秒',value.second,59,3),('毫秒',value.microsecond//1000,999,4)]:
            var=tk.StringVar(value=str(n));self.time_vars.append(var)
            ttk.Spinbox(clock,textvariable=var,from_=0,to=hi,width=width).pack(side='left')
            ttk.Label(clock,text=label).pack(side='left',padx=3)
        def apply():
            try:
                h,m,s,ms=[int(v.get()) for v in self.time_vars]
                if not 0<=ms<=999:raise ValueError()
                result=datetime(year.get(),month.get(),day.get(),h,m,s,ms*1000)
            except (ValueError,tk.TclError):
                messagebox.showerror('时间无效','请检查日期和时、分、秒、毫秒的范围。',parent=win);return
            self.variable.set(result.strftime('%Y-%m-%d %H:%M:%S.')+f'{ms:03d}');win.destroy()
            if self.on_change:self.on_change()
        buttons=ttk.Frame(win,padding=10);buttons.pack(fill='x')
        ttk.Button(buttons,text='清空',command=lambda:(self.variable.set(''),win.destroy())).pack(side='left')
        ttk.Button(buttons,text='取消',command=win.destroy).pack(side='right')
        ttk.Button(buttons,text='确定',command=apply).pack(side='right',padx=5)
