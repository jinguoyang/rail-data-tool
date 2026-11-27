import tkinter as tk
from tkinter import ttk

class MultiSelect(ttk.Frame):
    def __init__(self,parent,variable,width=12):
        super().__init__(parent);self.variable=variable;self.values=[]
        self.entry=ttk.Entry(self,textvariable=variable,width=width,state='readonly',style='MultiSelect.TEntry');self.entry.pack(side='left',fill='x',expand=True)
        self.clear_button=ttk.Button(self.entry,text='×',style='InlineClear.TButton',command=lambda:self.variable.set(''))
        self.clear_button.place(relx=1.0,x=-3,rely=.5,anchor='e',width=18,height=18)
        self.variable.trace_add('write',lambda *_:self.hide_tip())
        self.button=ttk.Button(self,text='选择',width=4,style='Clear.TButton',command=self.open);self.button.pack(side='left',padx=(2,0))
        self.tip=None;self.timer=None
        self.entry.bind('<Enter>',self.schedule_tip);self.entry.bind('<Leave>',self.hide_tip);self.entry.bind('<Destroy>',self.hide_tip)
    def __setitem__(self,key,value):
        if key=='values':self.values=[str(x) for x in value if str(x)]
        else:super().__setitem__(key,value)
    def __getitem__(self,key):
        return tuple(['']+self.values) if key=='values' else super().__getitem__(key)
    def configure(self,**kwargs):
        state=kwargs.pop('state',None)
        if state:self.button.configure(state=state);self.entry.configure(state='disabled' if state=='disabled' else 'readonly');self.clear_button.configure(state=state)
        if kwargs:super().configure(**kwargs)
    def hide_tip(self,event=None):
        if self.timer is not None:
            try:self.after_cancel(self.timer)
            except tk.TclError:pass
            self.timer=None
        if self.tip is not None:
            try:self.tip.destroy()
            except tk.TclError:pass
            self.tip=None
    def schedule_tip(self,event=None):
        self.hide_tip()
        if not self.variable.get():return
        def show():
            self.timer=None
            values=[v for v in self.variable.get().split(',') if v]
            if not values:return
            self.tip=tk.Toplevel(self);self.tip.wm_overrideredirect(True)
            text='已选择：\n'+'、'.join(values)
            tk.Label(self.tip,text=text,justify='left',wraplength=520,background='#fffde9',relief='solid',borderwidth=1,padx=8,pady=5).pack()
            self.tip.update_idletasks();x=max(0,min(self.winfo_rootx(),self.winfo_screenwidth()-self.tip.winfo_reqwidth()));y=max(0,min(self.winfo_rooty()+self.winfo_height(),self.winfo_screenheight()-self.tip.winfo_reqheight()))
            self.tip.wm_geometry(f'+{x}+{y}')
        self.timer=self.after(400,show)
    def open(self):
        self.hide_tip();parent=self.winfo_toplevel();win=tk.Toplevel(parent);win.title('选择');win.transient(parent)
        bar=ttk.Frame(win,padding=8);bar.pack(side='bottom',fill='x')
        listing=ttk.Frame(win,padding=(8,8,8,0));listing.pack(fill='both',expand=True)
        box=tk.Listbox(listing,selectmode='multiple',exportselection=False);scroll=ttk.Scrollbar(listing,command=box.yview);box.configure(yscrollcommand=scroll.set);scroll.pack(side='right',fill='y');box.pack(fill='both',expand=True)
        selected=set(filter(None,self.variable.get().split(',')))
        for i,v in enumerate(self.values):
            box.insert('end',v)
            if v in selected:box.selection_set(i)
        ttk.Button(bar,text='全选',command=lambda:box.selection_set(0,'end')).pack(side='left',padx=4)
        ttk.Button(bar,text='清空',command=lambda:box.selection_clear(0,'end')).pack(side='left',padx=4)
        def apply():self.variable.set(','.join(self.values[i] for i in box.curselection()));win.destroy()
        ttk.Button(bar,text='确定',command=apply).pack(side='right',padx=4)
        win.update_idletasks();width=max(420,bar.winfo_reqwidth()+20);height=430
        x=max(0,min(win.winfo_screenwidth()-width,parent.winfo_rootx()+(parent.winfo_width()-width)//2));y=max(0,min(win.winfo_screenheight()-height,parent.winfo_rooty()+(parent.winfo_height()-height)//2))
        win.geometry(f'{width}x{height}+{x}+{y}');win.minsize(width,250)
