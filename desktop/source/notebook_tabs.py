"""Native notebook tabs with matching label widths and a selected outline."""

import tkinter as tk
from tkinter import ttk


LABEL_GUTTER = 8


class Notebook(ttk.Notebook):
    def __init__(self, parent):
        style = ttk.Style(parent)
        root = parent._root()
        if 'Rail.TabOutline' not in style.element_names():
            # Preserve the native surface and vertical sizing. Inset the native
            # focus and label elements horizontally from the selection border.
            blank = tk.PhotoImage(master=root, width=5, height=5)
            outline = tk.PhotoImage(master=root, width=5, height=5)
            for rectangle in ((1,1,4,2),(1,3,4,4),(1,2,2,3),(3,2,4,3)):
                outline.put('#63768a',to=rectangle)
            style.element_create('Rail.TabOutline','image',blank,('selected',outline),
                                 border=2,padding=(LABEL_GUTTER,0),sticky='nsew')
            element, options = style.layout('TNotebook.Tab')[0]
            options['children'] = [('Rail.TabOutline',dict(sticky='nsew',children=options['children']))]
            style.layout('Rail.TNotebook.Tab',[(element,options)])
            style.map('Rail.TNotebook.Tab',expand=[('selected',(0,0,0,0)),('!selected',(0,0,0,0))])
            root.rail_tab_images = (blank,outline)
        super().__init__(parent,style='Rail.TNotebook')
        self._label_space = tk.PhotoImage(master=self,width=1,height=1)
        self._width_job = None
        self.bind('<Configure>',self._schedule_width,add='+')

    def add(self, child, **options):
        super().add(child,**options)
        self._schedule_width()

    def tab(self, tab_id, option=None, **options):
        result = super().tab(tab_id,option,**options)
        if 'text' in options:
            self._schedule_width()
        return result

    def _schedule_width(self,_event=None):
        if self._width_job is None:
            self._width_job = self.after_idle(self._size_labels)

    def _size_labels(self):
        self._width_job = None
        tabs = self.tabs()
        if len(tabs)<2:
            return
        style = ttk.Style(self)
        font = style.lookup('Rail.TNotebook.Tab','font') or 'TkDefaultFont'
        widths = [self.tk.getint(self.tk.call('font','measure',font,'-displayof',self,self.tab(tab,'text')))
                  for tab in tabs]
        width = max(1,*widths)
        available = self.winfo_width()
        if available>1:
            # A long preview filename keeps its native width when duplicating
            # that width would push the other tabs outside the available space.
            room = available - (16+2*LABEL_GUTTER)*len(tabs)
            if width*len(tabs) > room:
                width = max(1,min(widths))
        if self._label_space.width()!=width:
            self._label_space.configure(width=width)
        for tab in tabs:
            if not self.tab(tab,'image'):
                super().tab(tab,image=self._label_space,compound='center')

    def destroy(self):
        if self._width_job is not None:
            self.after_cancel(self._width_job)
        super().destroy()
