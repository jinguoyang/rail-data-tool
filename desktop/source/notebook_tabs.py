"""Native notebook tabs with matching label widths and a selected outline."""

import tkinter as tk
from tkinter import ttk


LABEL_GUTTER = 20
# The native Vista frame and label padding already supply 4 px per side.
LABEL_INSET = LABEL_GUTTER - 4


class Notebook(ttk.Notebook):
    def __init__(self, parent):
        style = ttk.Style(parent)
        root = parent._root()
        if 'Rail.TabOutline' not in style.element_names():
            # Keep the native tab surface and use one outline for selection and
            # keyboard focus, without the native dotted ring around the label.
            # Tk tiles the image centre and sides when it draws the element.
            # A tab-sized source avoids tiling a single transparent pixel across each tab.
            image_width, image_height = 512, 32
            blank = tk.PhotoImage(master=root,width=image_width,height=image_height)
            outline = tk.PhotoImage(master=root,width=image_width,height=image_height)
            focused = tk.PhotoImage(master=root,width=image_width,height=image_height)
            right, bottom = image_width-2,image_height-2
            rectangles = ((1,1,right+1,2),(1,bottom,right+1,bottom+1),
                          (1,2,2,bottom),(right,2,right+1,bottom))
            for rectangle in rectangles:
                outline.put('#63768a',to=rectangle)
                focused.put('#334b61',to=rectangle)
            style.element_create('Rail.TabOutline','image',blank,
                                 ('selected','focus',focused),('selected',outline),
                                 width=5,height=5,border=2,padding=(LABEL_INSET,0),sticky='nsew')
            element, options = style.layout('TNotebook.Tab')[0]
            _, padding = options['children'][0]
            _, focus = padding['children'][0]
            # Retain the native focus element's one-pixel inset without drawing it.
            style.element_create('Rail.TabFocusInset','image',blank,width=1,height=1,padding=1)
            padding['children'] = [('Rail.TabFocusInset',focus)]
            options['children'] = [('Rail.TabOutline',dict(sticky='nsew',children=options['children']))]
            style.layout('Rail.TNotebook.Tab',[(element,options)])
            style.map('Rail.TNotebook.Tab',expand=[('selected',(0,0,0,0)),('!selected',(0,0,0,0))])
            root.rail_tab_images = (blank,outline,focused)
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
            room = available - (16+2*LABEL_INSET)*len(tabs)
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
