"""Fixed-size application notices with scrollable text and explicit confirmation."""
import tkinter as tk
from tkinter import ttk


def text_window(parent,title,content):
    win=tk.Toplevel(parent)
    win.title(title)
    if parent is not None: win.transient(parent.winfo_toplevel())
    win.geometry('760x480')
    win.resizable(False,False)
    frame=ttk.Frame(win,padding=10)
    frame.pack(fill='both',expand=True)
    text=tk.Text(frame,wrap='word')
    bar=ttk.Scrollbar(frame,command=text.yview)
    bar.pack(side='right',fill='y')
    text.configure(yscrollcommand=bar.set)
    text.pack(fill='both',expand=True)
    text.insert('1.0',str(content))
    text.configure(state='disabled')
    return win


def _notice(title,message,*,parent=None,question=False,alternative=None,**options):
    parent=parent or tk._default_root
    win=text_window(parent,title,message)
    actions=ttk.Frame(win,padding=(10,0,10,10))
    actions.pack(side='bottom',fill='x',before=win.winfo_children()[0])
    result=[False]
    previous=win.grab_current()
    def finish(value=False):
        result[0]=value
        win.destroy()
    if alternative:
        ttk.Button(actions,text=alternative,command=lambda:finish('switch')).pack(side='right',padx=4)
    if question:
        ttk.Button(actions,text='取消',command=finish).pack(side='right',padx=4)
    confirm=ttk.Button(actions,text='确认' if question else '确定',command=lambda:finish(True))
    confirm.pack(side='right',padx=4)
    win.protocol('WM_DELETE_WINDOW',finish)
    win.bind('<Escape>',lambda event:finish())
    win.wait_visibility()
    win.grab_set()
    confirm.focus_set()
    win.wait_window()
    if previous is not None and previous.winfo_exists(): previous.grab_set()
    return result[0] if question else 'ok'


def showinfo(title,message,**options): return _notice(title,message,**options)
def showerror(title,message,**options): return _notice(title,message,**options)
def showwarning(title,message,**options): return _notice(title,message,**options)
def askyesno(title,message,**options): return _notice(title,message,question=True,**options)


class StatusLabel(ttk.Label):
    """Display one line while keeping the original status available for copying."""
    def __init__(self,parent,variable,**options):
        self.display=tk.StringVar(master=parent)
        super().__init__(parent,textvariable=self.display,width=1,**options)
        def update(*args):
            self.display.set(' '.join(variable.get().splitlines())[:500])
        token=variable.trace_add('write',update)
        self.bind('<Destroy>',lambda event:variable.trace_remove('write',token) if event.widget==self else None,add='+')
        update()
