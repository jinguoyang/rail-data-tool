from __future__ import annotations
import dialogs as messagebox
import argparse
import os
import copy
import json
import math
import shutil
from pathlib import Path
import queue
import sqlite3
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog
import traceback
import zlib
from datetime import datetime

import core
import issues
import trends
import presets
import quality
import protocol_compare
from workspace import archive_queries, Workspace, SQLitePresets, inspect_inputs, review_analysis_inputs
from desktop_windows import DesktopWindows
from notebook_tabs import Notebook
from ui_commands import bind_action, menu_button
from protocol_filters import ProtocolFilters
import sorting
from datetime_picker import DateTimePicker
from multi_select import MultiSelect
from app_version import read_version


BASE=Path(sys.executable).parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent.parent


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f'车辆原始数据工具  |  {read_version()}')
        self.geometry('1500x980'); self.minsize(1100,720)
        self.after_idle(self.center_startup)
        self.configure(bg='#f4f5f7')
        self.db=None; self.db_path=None; self.paths=[]; self.file_info=[]; self.import_review=None
        self.bounds_job = None
        self.bounds_workers = []
        self.protocol=core.default_protocol(); self.decoder=core.Decoder(self.protocol)
        self.defs=core.signal_defs(self.protocol); self.chosen=[]
        self.events=queue.Queue(); self.cancel=threading.Event(); self.busy=False
        self.sort_key='time'; self.sort_desc=False; self.source_numbers={}
        self.page_no=0; self.total=0; self.current_id=None; self.raw=b''
        self.where='1=1'; self.args=[]; self.base_where='1=1'; self.base_args=[]
        self.issue_category=None; self.issue_scan_path=None; self.issue_scan_result=None; self.issue_scan_signature=None
        self.quality_path=None;self.quality_result=None;self.quality_signature=None;self.quality_group=None;self.quality_page=0
        self.trace_data={}; self.trace_coords=[]; self.trace_range=None;self.trend_export=None
        self.visible_protocols=None
        self.controls=[]; self.active_protocol=self.protocol
        self.workspace=Workspace(BASE)
        self.protocol_selection=None
        self.protocol_explicit=False
        self.preset_store=SQLitePresets(self.workspace)
        try:
            self.workspace.import_presets()
        except (OSError,ValueError,sqlite3.Error) as exc:
            self.after_idle(lambda error=str(exc):messagebox.showerror('关注组合迁移失败',error,parent=self))
        self.windows=DesktopWindows(self)
        style=ttk.Style(self); style.theme_use('vista' if 'vista' in style.theme_names() else 'clam')
        style.configure('.',font=('Microsoft YaHei UI',10),background='#f4f5f7')
        style.configure('TButton',padding=(10,6))
        style.configure('MultiSelect.TEntry',padding=(3,2,23,2))
        style.configure('InlineClear.TButton',padding=0,anchor='center',font=('Arial',8),foreground='#56636e')
        style.map('InlineClear.TButton',foreground=[('disabled','#aaaaaa'),('!disabled','#56636e')])
        style.configure('Clear.TButton',padding=(3,2),foreground='#111111',font=('Microsoft YaHei UI',9))
        style.map('Clear.TButton',foreground=[('disabled','#999999'),('!disabled','#111111')])
        style.configure('Treeview',rowheight=28,font=('Microsoft YaHei UI',10),background='white',fieldbackground='white')
        style.configure('Treeview.Heading',font=('Microsoft YaHei UI',10,'bold'),background='#e8ebee',padding=6)
        style.map('Treeview',background=[('selected','#dce9f5')],foreground=[('selected','#162c42')])
        style.configure('Title.TLabel',font=('Microsoft YaHei UI',19,'bold'),foreground='#263747')
        style.configure('Note.TLabel',foreground='#66717b',font=('Microsoft YaHei UI',9))
        self.build_ui()
        self.analysis_widgets=[]
        def collect(widget):
            for child in widget.winfo_children():
                if isinstance(child,(ttk.Button,ttk.Menubutton,ttk.Checkbutton,ttk.Radiobutton,ttk.Entry,ttk.Combobox)):
                    self.analysis_widgets.append((child,child.instate(['readonly'])))
                collect(child)
        collect(self.filterbar);collect(self.tabs);self.update_analysis_controls()
        self.bind_all('<Map>',self.center_popup_on_map,add='+')
        self.wm_protocol('WM_DELETE_WINDOW',self.close_app)
        self.poll_id=self.after(100,self.poll)

    def center_startup(self):
        self.update_idletasks()
        left, top, right, bottom = 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes
            area = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0):
                left, top, right, bottom = area.left, area.top, area.right, area.bottom
        border = max(0, self.winfo_rootx() - self.winfo_x())
        title = max(0, self.winfo_rooty() - self.winfo_y())
        available_width = max(1, right - left - border * 2)
        available_height = max(1, bottom - top - title - border)
        width, height = min(1500, available_width), min(980, available_height)
        self.minsize(min(1100, width), min(720, height))
        self.geometry(f'{width}x{height}+{left + (right-left-width-border*2)//2}+{top + (bottom-top-height-title-border)//2}')

    def center_popup_on_map(self,event):
        win=event.widget
        if not isinstance(win,tk.Toplevel) or getattr(win,'_center_scheduled',False):return
        win._center_scheduled=True
        def center():
            try:
                if not win.winfo_exists() or win.overrideredirect() or win.state()!='normal':return
                parent=win.master.winfo_toplevel() if win.master else self
                if not parent.winfo_exists():return
                win.update_idletasks()
                width=max(win.winfo_width(),win.winfo_reqwidth());height=max(win.winfo_height(),win.winfo_reqheight())
                x=parent.winfo_rootx()+(parent.winfo_width()-width)//2;y=parent.winfo_rooty()+(parent.winfo_height()-height)//2
                x=max(0,min(win.winfo_screenwidth()-width,x));y=max(0,min(win.winfo_screenheight()-height,y))
                win.geometry(f'+{x}+{y}')
            except tk.TclError:pass
        win.after_idle(center)

    def update_analysis_controls(self):
        disabled=self.db is None or self.busy
        for widget,readonly in self.analysis_widgets:
            if disabled:widget.state(['disabled'])
            else:
                widget.state(['!disabled'])
                if readonly:widget.state(['readonly'])
        self.update_file_list_button()
        if hasattr(self,'export_button'):
            self.export_button.state(['!disabled'] if not disabled and self.trend_export is not None else ['disabled'])
        if hasattr(self, 'cancel_bounds_button'):
            job = self.bounds_job
            active = job and job['scan_missing'] and not job['cancel'].is_set()
            self.cancel_bounds_button.state(['!disabled'] if active else ['disabled'])

    def invalidate_trend_export(self):
        self.trend_export=None
        if hasattr(self,'export_button'):self.export_button.state(['disabled'])

    def button(self,parent,text,command):
        b=ttk.Button(parent,text=text,command=command); b.pack(side='left',padx=(0,7))
        self.controls.append(b); return b

    def show_page(self, name):
        page = self.pages.get(name)
        if page is None or not page.winfo_exists():
            if name == '数据下载':
                self.windows.download()
            elif name == '协议编辑器':
                self.windows.protocols()
            return
        if getattr(self, 'current_page', None) == name and page.winfo_manager():
            return
        for current in self.pages.values():
            if current.winfo_exists():
                current.pack_forget()
        page.pack(fill='both', expand=True)
        self.current_page = name
        self.page_title.set(name)
        self.home_button.state(['disabled'] if name == '主页' else ['!disabled'])

    def build_ui(self):
        nav = ttk.Frame(self, padding=(12, 6))
        nav.pack(fill='x')
        self.home_button = ttk.Button(nav, text='⌂ 主页', command=lambda: self.show_page('主页'), style='Clear.TButton')
        self.home_button.pack(side='left')
        self.page_title = tk.StringVar(value='主页')
        ttk.Label(nav, textvariable=self.page_title).pack(side='left', padx=12)
        self.page_host = ttk.Frame(self)
        self.page_host.pack(fill='both', expand=True)
        home = ttk.Frame(self.page_host)
        analysis = ttk.Frame(self.page_host)
        self.analysis_panel = analysis
        self.pages = {'主页': home, '数据分析': analysis}
        self.home_actions = {}
        menu = ttk.Frame(home, padding=24)
        menu.place(relx=.5, rely=.45, anchor='center', relwidth=.92)
        ttk.Label(menu, text='选择工作模块', font=('Microsoft YaHei UI', 17, 'bold'), foreground='#263747').grid(row=0, column=0, columnspan=3, sticky='w', pady=(0, 22))
        for col, (name, description, action) in enumerate([
                ('数据下载', '选择 HDFS 数据，查询并导出原始文件', self.windows.download),
                ('数据分析', '打开本地数据，查看报文与信号趋势', lambda: self.show_page('数据分析')),
                ('协议编辑器', '维护线路解析协议和协议包头', self.windows.protocols)]):
            card = ttk.Frame(menu, padding=16, relief='solid', borderwidth=1)
            card.grid(row=1, column=col, sticky='nsew', padx=(0, 14) if col < 2 else 0)
            tk.Frame(card, height=3, background='#c00000').pack(fill='x', pady=(0, 18))
            entry = ttk.Button(card, text=name, command=action, padding=(12, 24))
            entry.pack(fill='x')
            self.home_actions[name] = entry
            ttk.Label(card, text=description, style='Note.TLabel', wraplength=255).pack(fill='x', pady=(14, 6))
            menu.columnconfigure(col, weight=1, uniform='home')
        bar=ttk.Frame(analysis,padding=(18,10)); bar.pack(fill='x')
        self.button(bar,'添加文件',self.choose_files)
        self.button(bar,'选择解析协议',self.windows.choose_analysis_protocol)
        self.button(bar,'建立分析',self.start_import)
        self.button(bar,'分析管理',self.windows.local_disks)
        self.file_count = tk.StringVar(value='已选 0 个文件')
        self.file_list_button = ttk.Button(bar, textvariable=self.file_count, command=self.manage_files,
                                           style='Clear.TButton')
        self.file_list_button.pack(side='left', padx=4)
        self.cancel_button=ttk.Button(bar,text='取消任务',command=self.cancel.set,state='disabled')
        self.cancel_button.pack(side='right')
        summary=ttk.Frame(analysis,padding=(18,0,18,8)); summary.pack(fill='x')
        self.summary=tk.StringVar(value='尚未导入文件。请选择 Parquet，或从「分析管理」导入已有分析。')
        ttk.Label(summary,textvariable=self.summary,wraplength=1250).pack(anchor='w')
        self.protocol_label=tk.StringVar(value='新建分析协议：仅包头；可选择协议以解析业务信号')
        self.value_mode=tk.StringVar(value='parsed')
        filterbar = ttk.LabelFrame(analysis, text='筛选（UTC+08:00）', padding=8)
        self.filterbar = filterbar
        filterbar.pack(fill='x', padx=18, pady=(0, 8))
        self.train=tk.StringVar(); self.frequency=tk.StringVar(); self.start=tk.StringVar(); self.end=tk.StringVar(); self.only_bad=tk.BooleanVar()
        conditions=ttk.Frame(filterbar); conditions.pack(fill='x')
        times=conditions
        for text,var,width in [('车辆',self.train,20),('频率编码',self.frequency,10),('开始',self.start,24),('结束',self.end,24)]:
            row=conditions if text in ('车辆','频率编码') else times
            ttk.Label(row,text=text).pack(side='left',padx=(5,4))
            w=MultiSelect(row,variable=var,width=width) if text in ('车辆','频率编码') else DateTimePicker(row,variable=var,width=width)
            w.pack(side='left'); self.controls.append(w)
            if text=='车辆': self.train_box=w
            if text=='频率编码': self.freq_box=w
            if text=='开始': self.start_picker=w
            if text=='结束': self.end_picker=w
        filter_actions=ttk.Frame(conditions);filter_actions.pack(side='right')
        chk=ttk.Checkbutton(filter_actions,text='仅报文异常',variable=self.only_bad);chk.pack(side='left',padx=8);self.controls.append(chk)
        self.button(filter_actions,'查询',self.apply_filter)
        self.button(filter_actions,'重置',self.reset_filter)
        self.tabs=Notebook(analysis); self.tabs.pack(fill='both',expand=True,padx=18)
        packets=ttk.Frame(self.tabs); trends=ttk.Frame(self.tabs); catalog=ttk.Frame(self.tabs); info=ttk.Frame(self.tabs); quality_tab=ttk.Frame(self.tabs)
        self.packet_tab=packets;self.info_tab=info;self.trends_tab=trends
        self.tabs.add(info,text='  文件与解析说明  ')
        self.tabs.add(packets,text='  报文与字段  ')
        self.tabs.add(catalog,text='  协议信号与关注项  ')
        self.tabs.add(trends,text='  信号趋势  ')
        self.tabs.add(quality_tab,text='  数据质量  ')
        self.make_quality_tab(quality_tab)
        self.make_packet_tab(packets); self.make_chart_tab(trends); self.make_catalog_tab(catalog)
        self.make_issue_panel(info)
        details = ttk.Frame(info)
        details.pack(fill='both', expand=True)
        self.info = tk.Text(details, wrap='word', font=('Microsoft YaHei UI', 10),
                            padx=16, pady=12, bg='white', relief='flat', state='disabled')
        self.info_scrollbar = ttk.Scrollbar(details, orient='vertical', command=self.info.yview)
        self.info.configure(yscrollcommand=self.info_scrollbar.set)
        self.info_scrollbar.pack(side='right', fill='y')
        self.info.pack(side='left', fill='both', expand=True)
        bottom=ttk.Frame(analysis,padding=(18,8)); bottom.pack(fill='x')
        self.progress=ttk.Progressbar(bottom,length=200,maximum=100);self.progress.pack(side='right')
        self.loading=ttk.Progressbar(bottom,length=120,mode='indeterminate')
        self.status=tk.StringVar(value='就绪')
        messagebox.StatusLabel(bottom,self.status,anchor='w',relief='sunken',padding=(4,3)).pack(side='left',fill='x',expand=True)
        self.refresh_catalog(); self.refresh_chosen(); self.show_info()
        self.show_page('主页')

    def tree(self,parent,columns):
        frame=ttk.Frame(parent); frame.pack(fill='both',expand=True)
        tree=ttk.Treeview(frame,columns=[c[0] for c in columns],show='headings',selectmode='browse',height=8)
        for key,label,width in columns:
            tree.heading(key,text=label); tree.column(key,width=width,minwidth=45,stretch=True)
        sy=ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
        sx=ttk.Scrollbar(frame,orient='horizontal',command=tree.xview)
        tree.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
        tree.grid(row=0,column=0,sticky='nsew'); sy.grid(row=0,column=1,sticky='ns'); sx.grid(row=1,column=0,sticky='ew')
        frame.rowconfigure(0,weight=1); frame.columnconfigure(0,weight=1)
        return tree

    def make_packet_tab(self,parent):
        pager=ttk.Frame(parent,padding=6); pager.pack(fill='x')
        self.button(pager,'上一页',lambda:self.move_page(-1)); self.button(pager,'下一页',lambda:self.move_page(1))
        self.page_label=tk.StringVar(value='每页 200 条'); ttk.Label(pager,textvariable=self.page_label).pack(side='left',padx=10)
        self.issue_filter_label=tk.StringVar(value='')
        self.button(pager,'清除异常筛选',self.clear_issue_filter)
        ttk.Label(pager,textvariable=self.issue_filter_label,style='Note.TLabel').pack(side='left',padx=4)
        exports=ttk.Frame(pager);exports.pack(side='right')
        self.raw_export_button, self.raw_export_menu = menu_button(exports, '导出原始报文', [
            ('当前选中报文（BIN）', self.export_raw), ('当前筛选范围（ZIP）', self.export_bundle)])
        self.raw_export_button.pack(side='right')
        self.raw_export_menu.configure(postcommand=self.update_raw_export_menu)
        vertical=ttk.Panedwindow(parent,orient='vertical'); vertical.pack(fill='both',expand=True)
        self.packet_vertical=vertical
        self.packet_layout_ready=False
        vertical.bind('<Map>',lambda e:self.after_idle(self.layout_packets))
        vertical.bind('<Configure>',lambda e:self.after_idle(self.layout_packets))
        table=ttk.Frame(vertical); vertical.add(table,weight=3)
        self.packet_tree=self.tree(table,[('id','序号',65),('source','来源文件',230),('row','源行',75),('time','时间',190),('train','车辆',65),('freq','频率',65),('size','载荷字节',80),('status','状态',90)])
        self.packet_tree.bind('<<TreeviewSelect>>',self.select_packet)
        self.packet_headings={key:self.packet_tree.heading(key,'text') for key in self.packet_tree['columns']}
        for key in self.packet_headings:
            self.packet_tree.heading(key,command=lambda k=key:self.sort_packets(k))
        low=ttk.Panedwindow(vertical,orient='horizontal'); vertical.add(low,weight=2)
        detail=ttk.Frame(low); raw=ttk.Frame(low); low.add(detail,weight=1); low.add(raw,weight=1)
        self.packet_note=tk.StringVar(value='选择报文后，显示所关注信号的值与原始字节。')
        ttk.Label(detail,textvariable=self.packet_note,wraplength=630,padding=6).pack(fill='x')
        self.field_tree=self.tree(detail,[('name','字段',180),('english','英文名',160),('value','信号值',100),('raw','原值',90),('pos','绝对字节',80),('unit','单位',60)])
        self.field_tree.tag_configure('header',background='#edf3f8')
        self.field_tree.tag_configure('signal',background='#ffffff')
        self.field_tree.bind('<<TreeviewSelect>>',self.highlight_field)
        ttk.Label(raw,text='原始字节（十六进制） · 包头 / 有效载荷 / 包尾',padding=6).pack(anchor='w')
        rawframe=ttk.Frame(raw); rawframe.pack(fill='both',expand=True)
        self.hex=tk.Text(rawframe,wrap='none',font=('Consolas',10),bg='#fafbfc',relief='flat',height=8)
        y=ttk.Scrollbar(rawframe,command=self.hex.yview); self.hex.configure(yscrollcommand=y.set)
        self.hex.pack(side='left',fill='both',expand=True); y.pack(side='right',fill='y')
        self.hex.tag_configure('field',background='#ffe4ad'); self.hex.configure(state='disabled')

    def layout_packets(self):
        pane=self.packet_vertical
        if not pane.winfo_ismapped() or pane.winfo_height()<220: return
        height=pane.winfo_height()
        target=int(height*.52) if not self.packet_layout_ready else max(100,min(height-100,pane.sashpos(0)))
        self.packet_layout_ready=True
        if pane.sashpos(0)!=target: pane.sashpos(0,target)

    def make_chart_tab(self,parent):
        bar=ttk.Frame(parent,padding=8);bar.pack(fill='x')
        self.trend_ids=[];self.chart_signal=tk.StringVar(value='已选 0 个信号')
        self.button(bar,'信号筛选',self.choose_trends)
        ttk.Label(bar,text='车辆').pack(side='left',padx=(6,3))
        self.trend_vehicle=tk.StringVar();self.trend_vehicle_box=ttk.Combobox(bar,textvariable=self.trend_vehicle,state='readonly',width=9);self.trend_vehicle_box.pack(side='left',padx=3);self.controls.append(self.trend_vehicle_box)
        self.trend_vehicle.trace_add('write',lambda *_:self.invalidate_trend_export())
        for label,mode in [('解析后','parsed'),('原始值','raw')]:
            button=ttk.Radiobutton(bar,text=label,variable=self.value_mode,value=mode,command=self.change_value_mode);button.pack(side='left',padx=3);self.controls.append(button)
        self.button_right=ttk.Frame(bar);self.button_right.pack(side='right')
        self.button(self.button_right,'查询曲线',self.plot).pack_configure(side='right')
        self.export_button=self.button(self.button_right,'导出CSV',self.export);self.export_button.pack_configure(side='right')
        ttk.Label(self.button_right,textvariable=self.chart_signal).pack(side='right',padx=8)
        self.chart_note=tk.StringVar(value='')
        navigation=ttk.Frame(parent,padding=(8,0));self.chart_navigation=navigation
        self.trend_time=tk.StringVar();ttk.Label(navigation,text='定位时间').pack(side='left')
        DateTimePicker(navigation,self.trend_time,width=23,on_change=lambda:self.jump_chart(self.chart,self.trend_time.get())).pack(side='left',padx=4)
        right=ttk.Frame(navigation);right.pack(side='right')
        ttk.Button(right,text='全屏',command=self.fullscreen_chart).pack(side='right',padx=3)
        ttk.Button(right,text='显示全范围',command=self.reset_zoom).pack(side='right',padx=3)
        self.box_zoom=tk.BooleanVar(value=False)
        ttk.Checkbutton(right,text='框选放大',variable=self.box_zoom,command=lambda:setattr(self.chart,'box_zoom',self.box_zoom.get())).pack(side='right',padx=6)
        self.show_trend_gaps=tk.BooleanVar(value=False)
        ttk.Checkbutton(right,text='显示数据中断',variable=self.show_trend_gaps).pack(side='right',padx=6)
        self.axis_mode=tk.StringVar(value='shared')
        ttk.Radiobutton(right,text='独立纵轴',variable=self.axis_mode,value='independent',command=self.change_axis).pack(side='right',padx=3)
        ttk.Radiobutton(right,text='共用纵轴',variable=self.axis_mode,value='shared',command=self.change_axis).pack(side='right',padx=3)
        chart_host=ttk.Frame(parent);chart_host.pack(fill='both',expand=True,padx=8,pady=8)
        self.chart=trends.TrendCanvas(chart_host,on_packet=self.trend_packet)
        self.show_trend_gaps.trace_add('write',lambda *_:self.chart.set_show_gaps(self.show_trend_gaps.get()))
        scrollbar=ttk.Scrollbar(chart_host,orient='vertical',command=self.chart.yview)
        self.chart.configure(yscrollcommand=scrollbar.set);scrollbar.pack(side='right',fill='y')
        self.chart.pack(side='left',fill='both',expand=True)

    def change_axis(self):
        self.chart.set_axis_mode(self.axis_mode.get())

    def fullscreen_chart(self):
        win=tk.Toplevel(self); win.title('信号趋势 - 全屏'); win.state('zoomed')
        bar=ttk.Frame(win); bar.pack(fill='x')
        chart_host=ttk.Frame(win);chart_host.pack(fill='both',expand=True)
        chart=trends.TrendCanvas(chart_host,on_packet=lambda pid:(win.destroy(),self.trend_packet(pid)))
        scrollbar=ttk.Scrollbar(chart_host,orient='vertical',command=chart.yview)
        chart.configure(yscrollcommand=scrollbar.set);scrollbar.pack(side='right',fill='y')
        chart.pack(side='left',fill='both',expand=True)
        chart.set_axis_mode(self.axis_mode.get())
        chart.set_data(self.trace_data,self.chart_fields(),{group:gaps.intervals for group,gaps in self.chart.gaps.items()}, self.active_protocol)
        chart.set_visible(self.chart.visible_keys)
        chart.set_show_gaps(self.show_trend_gaps.get())
        gap_trace=self.show_trend_gaps.trace_add('write',lambda *_:chart.set_show_gaps(self.show_trend_gaps.get()))
        chart.bind('<Destroy>',lambda e:self.show_trend_gaps.trace_remove('write',gap_trace) if e.widget is chart else None,add='+')
        chart.view=self.chart.view;chart.redraw()
        box=tk.BooleanVar(value=self.box_zoom.get());chart.box_zoom=box.get()
        full_time=tk.StringVar(value=self.trend_time.get())
        ttk.Label(bar,text='定位时间').pack(side='left',padx=4)
        DateTimePicker(bar,full_time,width=23,on_change=lambda:self.jump_chart(chart,full_time.get())).pack(side='left',padx=4)
        ttk.Button(bar,text='显示全范围',command=chart.reset).pack(side='right',padx=3)
        ttk.Checkbutton(bar,text='框选放大',variable=box,command=lambda:setattr(chart,'box_zoom',box.get())).pack(side='right',padx=5)
        ttk.Checkbutton(bar,text='显示数据中断',variable=self.show_trend_gaps).pack(side='right',padx=6)
        ttk.Radiobutton(bar,text='独立纵轴',variable=self.axis_mode,value='independent',command=lambda:(self.change_axis(),chart.set_axis_mode('independent'))).pack(side='right')
        ttk.Radiobutton(bar,text='共用纵轴',variable=self.axis_mode,value='shared',command=lambda:(self.change_axis(),chart.set_axis_mode('shared'))).pack(side='right')
        def close():
            self.chart.set_visible(chart.visible_keys);self.chart.view=chart.view;self.chart.redraw();win.destroy()
        win.protocol('WM_DELETE_WINDOW',close);win.bind('<Escape>',lambda e:close())
    def jump_chart(self,chart,text):
        if not chart.series.timeline:messagebox.showinfo('定位时间','请先计算趋势',parent=chart.winfo_toplevel());return
        try:
            date=datetime.fromisoformat(text.strip())
            if date.tzinfo is None:date=date.replace(tzinfo=core.TZ)
            stamp=round(date.timestamp()*1000)
        except ValueError:messagebox.showerror('定位时间','请选择有效的日期和时间',parent=chart.winfo_toplevel());return
        actual=chart.jump(stamp)
        self.status.set('已定位最近采样时间 '+self.quality_time(actual))

    def choose_trends(self):
        if not self.chosen: messagebox.showinfo('趋势信号','请先添加关注信号'); return
        from tkinter import font as tkfont
        win=tk.Toplevel(self); win.title('选择趋势信号（最多32个）'); win.transient(self); win.grab_set()
        grid=ttk.Frame(win,padding=12);grid.pack(fill='both',expand=True)
        options={};font=tkfont.nametofont('TkDefaultFont');tooltip={'window':None,'timer':None}
        width=max(100,min(180,(win.winfo_screenwidth()-170)//5))
        def hide_tip(event=None):
            if tooltip['timer'] is not None:
                win.after_cancel(tooltip['timer']);tooltip['timer']=None
            if tooltip['window'] is not None:
                tooltip['window'].destroy();tooltip['window']=None
        def schedule_tip(widget,label):
            hide_tip()
            def show():
                tooltip['timer']=None
                if not widget.winfo_exists():return
                tip=tk.Toplevel(win);tip.wm_overrideredirect(True);tip.wm_geometry(f'+{widget.winfo_rootx()}+{widget.winfo_rooty()+widget.winfo_height()}')
                tk.Label(tip,text=label,background='#fffde9',relief='solid',borderwidth=1,padx=6,pady=3,wraplength=700,justify='left').pack()
                tooltip['window']=tip
            tooltip['timer']=win.after(450,show)
        for i,fid in enumerate(self.chosen):
            f=self.decoder.fields[fid];v=tk.BooleanVar(value=fid in self.trend_ids);options[fid]=v
            label=f"{f.get('name',fid)} [{fid}]";short=label
            if font.measure(short)>width:
                while short and font.measure(short+'…')>width:short=short[:-1]
                short+='…'
            cell=ttk.Frame(grid,width=width+30);cell.grid(row=i//5,column=i%5,sticky='nsew',padx=3,pady=4);cell.grid_propagate(False);cell.configure(height=28)
            button=ttk.Checkbutton(cell,text=short,variable=v);button.pack(fill='both',expand=True,anchor='w')
            button.bind('<Enter>',lambda e,w=button,t=label:schedule_tip(w,t));button.bind('<Leave>',hide_tip)
        for col in range(5):grid.columnconfigure(col,weight=1)
        def accept():
            ids=[k for k,v in options.items() if v.get()]
            if not 1<=len(ids)<=32:messagebox.showinfo('趋势信号','请选择1至32个信号',parent=win);return
            self.invalidate_trend_export();self.trend_ids=ids;self.chart_signal.set(f'已选 {len(ids)} 个信号');hide_tip();win.destroy()
        ttk.Button(win,text='确定',command=accept).pack(pady=(0,12))
        def close():hide_tip();win.destroy()
        win.protocol('WM_DELETE_WINDOW',close)
        win.update_idletasks();w=win.winfo_reqwidth();h=win.winfo_reqheight()
        x=max(0,min(win.winfo_screenwidth()-w,self.winfo_rootx()+(self.winfo_width()-w)//2));y=max(0,min(win.winfo_screenheight()-h,self.winfo_rooty()+(self.winfo_height()-h)//2))
        win.geometry(f'{w}x{h}+{x}+{y}')

    def trend_packet(self,pid):
        if self.busy: return
        self.locate_packet(pid)

    def make_catalog_tab(self,parent):
        self.search = tk.StringVar()
        self.catalog_filters = ProtocolFilters(parent, self.search_catalog, keyword=self.search)
        self.catalog_filters.pack(fill='x', padx=8, pady=4)
        self.catalog_frequency=self.catalog_filters.vars['frequency']
        self.catalog_freq_box=self.catalog_filters.boxes['frequency']
        bar=ttk.Frame(parent,padding=8); bar.pack(fill='x')
        def focus_catalog_search(event):
            if self.current_page == '数据分析' and self.tabs.select() == str(parent) and not self.busy:
                self.catalog_filters.keyword_entry.focus_set()
                return 'break'
        self.bind('<Control-f>', focus_catalog_search)
        self.catalog_page=0
        self.button(bar,'上一页',lambda:self.move_catalog(-1)); self.button(bar,'下一页',lambda:self.move_catalog(1))
        self.catalog_note=tk.StringVar(); ttk.Label(bar,textvariable=self.catalog_note,style='Note.TLabel').pack(side='left')
        self.all_protocols=tk.BooleanVar(value=False)
        self.catalog_scope=ttk.Checkbutton(bar,text='含其他车辆协议',variable=self.all_protocols,command=self.refresh_catalog)
        self.catalog_scope.pack(side='right'); self.controls.append(self.catalog_scope)
        pane=ttk.Panedwindow(parent,orient='horizontal'); pane.pack(fill='both',expand=True)
        left=ttk.Frame(pane); right=ttk.Frame(pane,padding=8); pane.add(left,weight=4); pane.add(right,weight=1)
        self.catalog=self.tree(left,[('name','信号名称',260),('pid','协议',55),('id','信号 ID',110),('loc','车厢',70),('type','类型',110),('offset','字节偏移',80),('bit','位偏移',65),('unit','单位',65),('order','包序号',70),('subsystem','子系统',130),('remark','备注',180)])
        self.catalog_sort=None; self.catalog_desc=False; self.catalog_labels=sorting.setup(self.catalog,self.sort_catalog)
        self.catalog.configure(selectmode='extended')
        self.catalog.bind('<Double-1>', lambda event: self.add_chosen() if self.catalog.identify_row(event.y) else None)
        bind_action(self.catalog, '<Return>', self.add_chosen)
        bind_action(self.catalog, '<KP_Enter>', self.add_chosen)
        ttk.Label(right,text='关注信号（最多 32 个）',font=('Microsoft YaHei UI',11,'bold')).pack(anchor='w')
        ttk.Label(right,text='用于单包检查及 CSV 导出。',style='Note.TLabel').pack(anchor='w',pady=8)
        footer = ttk.Frame(right)
        footer.pack(side='bottom', fill='x')
        buttons=ttk.Frame(footer); buttons.pack(fill='x',pady=(4, 2))
        self.button(buttons,'移除',self.remove_chosen)
        self.button(buttons,'扫描信号异常',self.scan_issue_signals)
        preset_buttons=ttk.Frame(footer);preset_buttons.pack(fill='x',pady=(2, 4))
        self.button(preset_buttons,'保存组合',self.save_signal_preset)
        self.button(preset_buttons,'加载 / 管理组合',self.manage_signal_presets)
        trend_actions = ttk.Frame(footer)
        trend_actions.pack(fill='x', pady=(2, 4))
        self.button(trend_actions, '查看所选趋势', self.show_chosen_trends)
        self.chosen_list = tk.Listbox(right, height=4, font=('Microsoft YaHei UI', 10),
                                     selectmode='extended', exportselection=False, relief='flat', bg='white')
        scroll = ttk.Scrollbar(right, command=self.chosen_list.yview)
        self.chosen_list.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.chosen_list.pack(fill='both', expand=True)
        bind_action(self.chosen_list, '<Delete>', self.remove_chosen)

        def fit_catalog_panes(_event=None):
            # Reserve enough width for the full action labels after DPI scaling.
            available = pane.winfo_width()
            minimum_right = footer.winfo_reqwidth() + 24
            if available > minimum_right + 240:
                position = available - minimum_right
                if pane.sashpos(0) > position:
                    pane.sashpos(0, position)

        pane.bind('<Configure>', fit_catalog_panes, add='+')
        pane.bind('<ButtonRelease-1>', fit_catalog_panes, add='+')

    def make_quality_tab(self,parent):
        bar=ttk.Frame(parent,padding=8);bar.pack(fill='x')
        ttk.Label(bar,text='检查范围').pack(side='left')
        self.quality_scope=tk.StringVar(value='全部数据')
        self.quality_scope_box=ttk.Combobox(bar,textvariable=self.quality_scope,values=('全部数据','当前车辆/频率/时间'),state='readonly',width=19)
        self.quality_scope_box.pack(side='left',padx=5);self.controls.append(self.quality_scope_box)
        self.quality_scope_box.bind('<<ComboboxSelected>>',lambda e:self.discard_quality() if self.quality_signature and self.quality_scope.get()!=self.quality_signature[0] else None)
        ttk.Label(bar,text='间断判定倍数').pack(side='left',padx=(10,4))
        self.quality_factor=tk.StringVar(value='1.5');entry=ttk.Entry(bar,textvariable=self.quality_factor,width=5);entry.pack(side='left');self.controls.append(entry)
        self.button(bar,'开始检查',self.scan_quality).pack_configure(side='right')
        self.quality_note=tk.StringVar(value='按车辆与周期查看覆盖范围、重复时间、间断和报文异常。')
        ttk.Label(parent,textvariable=self.quality_note,padding=(10,2),wraplength=1200).pack(fill='x')
        pane=ttk.Panedwindow(parent,orient='vertical');pane.pack(fill='both',expand=True,padx=8,pady=5)
        top=ttk.Frame(pane);bottom=ttk.Frame(pane);pane.add(top,weight=3);pane.add(bottom,weight=2)
        ttk.Label(top,text='车辆及周期概览',padding=4).pack(anchor='w')
        self.quality_groups=self.tree(top,[('train','车辆',100),('freq','频率编码',80),('first','最早时间',190),('last','最晚时间',190),('total','报文数',85),('invalid','时间无效',85),('duplicate','重复记录',85),('gaps','时间间断',85),('bad','报文异常',85)])
        self.quality_groups.bind('<<TreeviewSelect>>',self.select_quality_group)
        pager=ttk.Frame(bottom,padding=4);pager.pack(fill='x')
        ttk.Label(pager,text='时间明细').pack(side='left',padx=(0,10))
        self.button(pager,'上一页',lambda:self.move_quality_page(-1));self.button(pager,'下一页',lambda:self.move_quality_page(1))
        self.quality_page_text=tk.StringVar(value='选择上方车辆');ttk.Label(pager,textvariable=self.quality_page_text).pack(side='left')
        ttk.Label(pager,text='双击明细定位对应报文',style='Note.TLabel').pack(side='left',padx=12)
        self.quality_events=self.tree(bottom,[('kind','类型',100),('start','前一时间',190),('end','当前时间',190),('elapsed','间隔（毫秒）',120),('previous','前一报文',100),('packet','当前报文',100)])
        self.quality_events.bind('<Double-1>',self.open_quality_packet)

    @staticmethod
    def quality_time(stamp):
        return datetime.fromtimestamp(stamp/1000,core.TZ).strftime('%Y-%m-%d %H:%M:%S.%f')[:-3] if stamp is not None else '—'

    def discard_quality(self):
        path=self.quality_path
        if path and self.db:self.db.execute('DETACH DATABASE quality_scan')
        self.quality_path=None;self.quality_result=None;self.quality_signature=None;self.quality_group=None;self.quality_page=0
        if path and os.path.exists(path):os.unlink(path)
        if hasattr(self,'quality_groups'):
            self.quality_groups.delete(*self.quality_groups.get_children());self.quality_events.delete(*self.quality_events.get_children())
            self.quality_page_text.set('尚未检查');self.quality_note.set('检查范围或分析文件已变化，请重新检查。')

    def scan_quality(self):
        if self.busy:return
        if not self.db:messagebox.showinfo('数据质量','请先打开或建立分析文件');return
        try:factor=float(self.quality_factor.get())
        except ValueError:messagebox.showerror('数据质量','间断判定倍数请输入 1 至 10');return
        if not 1<=factor<=10:messagebox.showerror('数据质量','间断判定倍数请输入 1 至 10');return
        scope=self.quality_scope.get();where,args=('1=1',[]) if scope=='全部数据' else (self.base_where,list(self.base_args))
        signature=(scope,where,tuple(args),factor);path=self.db_path
        def run():return quality.scan(path,where,args,factor,self.cancel,lambda n,t:self.events.put(('progress',f'检查数据质量 {n:,}/{t:,}',100*n/max(1,t))))
        def done(result):
            try:
                current_where,current_args=('1=1',[]) if self.quality_scope.get()=='全部数据' else (self.base_where,list(self.base_args))
                if self.db_path!=path or (self.quality_scope.get(),current_where,tuple(current_args),float(self.quality_factor.get()))!=signature:
                    os.unlink(result['path']);self.status.set('检查条件已变化，请重新检查');return
                self.discard_quality();self.db.execute('ATTACH DATABASE ? AS quality_scan',(Path(result['path']).resolve().as_uri()+'?mode=ro',))
                self.quality_path=result['path'];self.quality_result=result;self.quality_signature=signature
                for r in self.db.execute('SELECT * FROM quality_scan.groups ORDER BY id'):
                    self.quality_groups.insert('','end',iid=str(r['id']),values=(r['train'] or '未知',r['frequency'] if r['frequency'] is not None else '未知',self.quality_time(r['first_ms']),self.quality_time(r['last_ms']),r['packets'],r['invalid_time'],r['duplicates'],r['gaps'],r['abnormal']))
                self.quality_note.set(f"{scope} · {result['rows']:,} 个报文、{result['groups']:,} 组；相邻间隔大于周期 × {factor:g} 计为时间间断。重复时间不等同于重复报文，间断不直接等同于丢包。")
                self.status.set('数据质量检查完成')
            except Exception as exc:
                if result['path']!=self.quality_path and os.path.exists(result['path']):os.unlink(result['path'])
                messagebox.showerror('无法显示质量结果',str(exc))
        self.start_job(run,done)

    def select_quality_group(self,event=None):
        if not self.quality_path:return
        ids=self.quality_groups.selection()
        if not ids:return
        self.quality_group=int(ids[0]);self.quality_page=0;self.refresh_quality_events()

    def move_quality_page(self,delta):
        if self.quality_group is None:return
        total=self.db.execute('SELECT count(*) FROM quality_scan.events WHERE group_id=?',(self.quality_group,)).fetchone()[0]
        self.quality_page=max(0,min(max(0,(total-1)//200),self.quality_page+delta));self.refresh_quality_events()

    def refresh_quality_events(self):
        if self.quality_group is None:return
        self.quality_events.delete(*self.quality_events.get_children())
        total=self.db.execute('SELECT count(*) FROM quality_scan.events WHERE group_id=?',(self.quality_group,)).fetchone()[0]
        rows=self.db.execute('SELECT * FROM quality_scan.events WHERE group_id=? ORDER BY id LIMIT 200 OFFSET ?',(self.quality_group,self.quality_page*200)).fetchall()
        for r in rows:self.quality_events.insert('','end',iid=str(r['id']),values=(r['kind'],self.quality_time(r['start_ms']),self.quality_time(r['end_ms']),r['elapsed_ms'],r['previous_id'],r['packet_id']))
        self.quality_page_text.set(f'共 {total:,} 条 · 第 {self.quality_page+1}/{max(1,(total+199)//200)} 页')

    def open_quality_packet(self,event=None):
        ids=self.quality_events.selection()
        if not ids or not self.quality_path:return
        row=self.db.execute('SELECT packet_id FROM quality_scan.events WHERE id=?',(int(ids[0]),)).fetchone()
        if row:self.locate_packet(row['packet_id'],self.quality_signature[0]=='全部数据')

    def locate_packet(self,pid,all_data=False):
        if not self.db:return
        if all_data:
            for v in (self.train,self.frequency,self.start,self.end):v.set('')
            self.refresh_trend_vehicles()
            if self.issue_scope.get()=='当前车辆/频率/时间':self.discard_issue_scan()
            self.base_where,self.base_args='1=1',[];self.refresh_issue_summary()
        self.issue_category=None;self.only_bad.set(False);self.rebuild_issue_query()
        self.sort_key='id';self.sort_desc=False
        rank=self.db.execute('SELECT count(*) FROM packets WHERE ('+self.where+') AND id<=?',(*self.args,pid)).fetchone()[0]
        exists=self.db.execute('SELECT 1 FROM packets WHERE ('+self.where+') AND id=?',(*self.args,pid)).fetchone()
        if not exists:messagebox.showinfo('定位报文','报文不在当前筛选范围内');return
        self.page_no=max(0,(rank-1)//200);self.refresh_page()
        self.packet_tree.selection_set(str(pid));self.packet_tree.see(str(pid));self.show_packet(pid);self.tabs.select(self.packet_tab)
        self.status.set(f'已定位报文 #{pid}')

    def make_issue_panel(self,parent):
        panel=ttk.LabelFrame(parent,text='异常汇总',padding=8);panel.pack(fill='x',padx=8,pady=8)
        actions=ttk.Frame(panel);actions.pack(fill='x')
        ttk.Label(actions,text='统计范围').pack(side='left',padx=(0,4))
        self.issue_scope=tk.StringVar(value='全部数据')
        scope=ttk.Combobox(actions,textvariable=self.issue_scope,values=('全部数据','当前车辆/频率/时间'),state='readonly',width=19)
        scope.pack(side='left',padx=(0,8));scope.bind('<<ComboboxSelected>>',self.change_issue_scope)
        self.issue_scope_box=scope;self.controls.append(scope)
        self.button(actions,'检查全部信号越界',self.scan_all_signal_bounds)
        self.cancel_bounds_button = ttk.Button(actions, text='取消后台越界检查', state='disabled',
                                               command=self.cancel_background_bounds)
        self.cancel_bounds_button.pack(side='right')
        self.button(actions,'扫描关注信号异常',self.scan_issue_signals)
        self.button(actions,'清除异常筛选',self.clear_issue_filter)
        self.issue_table=ttk.Treeview(panel,columns=('name','count','meaning'),show='headings',height=8,selectmode='browse')
        for key,label,width in [('name','异常类别',200),('count','报文数',95),('meaning','说明',600)]:
            self.issue_table.heading(key,text=label);self.issue_table.column(key,width=width,minwidth=70,stretch=(key=='meaning'))
        self.issue_table.pack(fill='x')
        self.issue_table.bind('<ButtonRelease-1>',self.click_issue)
        self.issue_table.bind('<Return>',self.select_issue)
        self.refresh_issue_summary()

    def refresh_issue_summary(self):
        if not hasattr(self,'issue_table'):return
        self.issue_table.delete(*self.issue_table.get_children())
        scope_where,scope_args=self.issue_scope_filter()
        counts=issues.packet_counts(self.db,scope_where,scope_args) if self.db else {x:0 for x in ('全部',*issues.PACKET_STATUSES)}
        rows=[('all','全部报文异常',counts['全部'],'按报文去重，不含信号扫描结果；类别可能重叠'),
              ('报文异常','报文异常',counts['报文异常'],'包头、包尾、长度或原始记录无法识别'),
              ('长度待核对','长度待核对',counts['长度待核对'],'声明长度与记录不一致，保留原报文'),
              ('协议未匹配','协议未匹配',counts['协议未匹配'],'车辆协议、频率或包序号未匹配'),
              ('车辆未匹配','车辆未匹配',counts['车辆未匹配'],'项目与原始车辆编码不在协议映射中'),
              ('字段异常','导入时字段异常',counts['字段异常'],'旧分析文件中已记录的字段异常')]
        result=self.issue_scan_result
        rows.extend([('bounds','信号越界',result['bounds'] if result else '未扫描','已关注信号的字段偏移超过报文范围'),
                     ('other','其他解析或读取异常',(result['other'] if result and result.get('kind')!='all_bounds' else (f"{result['other']}（仅匹配/读取）" if result and result['other'] else '未扫描')),'关注信号的脚本、类型或报文读取异常')])
        for key,name,count,meaning in rows:self.issue_table.insert('','end',iid=key,values=(name,count if self.db else '—',meaning))

    def issue_scope_filter(self):
        return ('1=1',[]) if self.issue_scope.get()=='全部数据' else (self.base_where,list(self.base_args))

    def change_issue_scope(self,event=None):
        if self.busy:return
        self.cancel_background_bounds()
        if self.issue_scan_result and self.issue_scan_signature!=self.scan_signature():self.discard_issue_scan()
        self.issue_category=None;self.rebuild_issue_query();self.refresh_issue_summary()
        if self.db:self.page_no=0;self.refresh_page()

    def scan_signature(self,kind=None):
        where,args=self.issue_scope_filter()
        if kind is None:kind=self.issue_scan_result.get('kind','selected') if self.issue_scan_result else 'selected'
        ids,mode=((),None) if kind=='all_bounds' else (tuple(self.chosen),self.value_mode.get())
        return (self.issue_scope.get(),where,tuple(args),ids,mode,kind)

    def discard_issue_scan(self):
        path=self.issue_scan_path
        if path and self.trend_export and self.trend_export[-1]==path:self.invalidate_trend_export()
        if path and self.db:
            self.db.execute('DETACH DATABASE issue_scan')
        self.issue_scan_path=None;self.issue_scan_result=None;self.issue_scan_signature=None
        if self.issue_category in ('bounds','other'):
            self.issue_category=None
            if hasattr(self,'issue_filter_label'):self.rebuild_issue_query()
        if path and os.path.exists(path):os.unlink(path)

    def scan_issue_signals(self):self.begin_issue_scan(False)

    def scan_all_signal_bounds(self):self.begin_issue_scan(True)

    def begin_issue_scan(self,all_bounds,notify=True):
        if self.busy:return
        self.cancel_background_bounds()
        if not self.db:messagebox.showinfo('信号异常扫描','请先打开或建立分析文件');return
        if not all_bounds and not self.chosen:messagebox.showinfo('信号异常扫描','请先在协议信号中添加关注信号');return
        path=self.db_path;where,args=self.issue_scope_filter();ids=list(self.chosen);mode=self.value_mode.get();kind='all_bounds' if all_bounds else 'selected';signature=self.scan_signature(kind)
        self.status.set('正在扫描已关注信号…')
        def run():
            report=lambda n,t:self.events.put(('progress',f'扫描信号异常 {n:,}/{t:,}',100*n/max(1,t)))
            if all_bounds:
                if where == '1=1':
                    return issues.cached_all_bounds(path, self.workspace.data / 'bounds-cache', self.cancel, force=True)
                return issues.scan_all_bounds(path,where,args,self.cancel,report)
            return issues.scan_signals(path,where,args,ids,mode,self.cancel,report)
        def done(result):
            try:
                if self.db_path!=path or self.scan_signature(kind)!=signature:
                    os.unlink(result['path']);self.status.set('筛选条件或关注信号已变化，请重新扫描');return
                self.discard_issue_scan()
                issues.attach_scan(self.db,result['path'])
                self.issue_scan_path=result['path'];self.issue_scan_result=result;self.issue_scan_signature=signature
                self.rebuild_issue_query();self.refresh_issue_summary();self.refresh_page()
                self.status.set(f"扫描完成：{result['scanned']:,} 个报文，{result['packets']:,} 个报文存在信号解析异常")
                if notify:
                    total=self.db.execute('SELECT count(*) FROM packets WHERE ('+where+')',args).fetchone()[0]
                    skipped=total-result['scanned']
                    title='全部信号越界检查完成' if all_bounds else '关注信号异常扫描完成'
                    lines=[f'范围内报文：{total:,} 条',f'已检查报文：{result["scanned"]:,} 条',f'跳过报文：{skipped:,} 条（报文异常或车辆、协议未匹配）',f'存在信号异常：{result["packets"]:,} 条',f'其中字段越界：{result["bounds"]:,} 条',f'其他异常：{result["other"]:,} 条']
                    if not all_bounds:lines.extend([f'关注信号：{result["signals"]:,} 个',f'未适用所选信号：{result["not_applicable"]:,} 条',f'数值模式：{"原始值" if mode=="raw" else "解析后"}'])
                    else:lines.append(f'未能检查边界的协议信号：{result["unknown"]:,} 个')
                    lines.extend(['','越界与其他异常可能出现在同一报文中。','可在“文件与解析说明”的异常汇总中查看并定位报文。'])
                    messagebox.showinfo(title,'\n'.join(lines),parent=self)
            except Exception as exc:
                if result['path']!=self.issue_scan_path and os.path.exists(result['path']):os.unlink(result['path'])
                messagebox.showerror('无法显示扫描结果',str(exc))
        self.start_job(run,done)

    def click_issue(self,event):
        key=self.issue_table.identify_row(event.y)
        if key:self.issue_table.selection_set(key);self.select_issue()

    def select_issue(self,event=None):
        if self.busy or not self.db:return
        selection=self.issue_table.selection()
        if not selection:return
        category=selection[0]
        if category in ('bounds','other') and not self.issue_scan_result:
            self.status.set('请先执行相应信号异常扫描');return
        if category=='other' and self.issue_scan_result.get('kind')=='all_bounds' and not self.issue_scan_result['other']:
            self.status.set('全部信号越界检查未扫描脚本，请添加关注信号后扫描解析异常');return
        if self.issue_scope.get()=='全部数据':
            if self.quality_signature and self.quality_signature[0]=='当前车辆/频率/时间' and (self.base_where,self.base_args)!=('1=1',[]):self.discard_quality()
            for v in (self.train,self.frequency,self.start,self.end):v.set('')
            self.refresh_trend_vehicles()
            self.base_where,self.base_args='1=1',[]
        self.issue_category=category;self.only_bad.set(False);self.page_no=0
        self.rebuild_issue_query();self.trace_data={};self.draw_chart();self.refresh_page()
        self.tabs.select(self.packet_tab)

    def rebuild_issue_query(self):
        self.where=self.base_where;self.args=list(self.base_args)
        category=self.issue_category
        if category=='all' or (category is None and self.only_bad.get()):
            self.where+=' AND status IN ('+','.join('?' for _ in issues.PACKET_STATUSES)+')'
            self.args.extend(issues.PACKET_STATUSES)
        elif category=='长度待核对':
            self.where+=" AND (status=? OR (status IN ('协议未匹配','车辆未匹配') AND error LIKE ?))"
            self.args.extend((category,'包头声明长度 %'))
        elif category in issues.PACKET_STATUSES:
            self.where+=' AND status=?';self.args.append(category)
        elif category in ('bounds','other') and self.issue_scan_path:
            self.where+=f' AND EXISTS (SELECT 1 FROM issue_scan.errors e WHERE e.packet_id=packets.id AND e.{category}=1)'
        names={'all':'全部报文异常','bounds':'信号越界','other':'其他信号解析异常'}
        self.issue_filter_label.set('异常筛选：'+names.get(category,category) if category else '')

    def clear_issue_filter(self):
        if self.busy or not self.db:return
        self.issue_category=None;self.only_bad.set(False);self.page_no=0
        self.rebuild_issue_query();self.trace_data={};self.draw_chart();self.refresh_page()
        if hasattr(self,'issue_table'):self.issue_table.selection_remove(self.issue_table.selection())

    def start_job(self,fn,done):
        if self.busy: return
        self.busy=True; self.cancel.clear(); self.progress['value']=0
        self.loading.pack(side='right',padx=(0,8));self.loading.start(12)
        self.cancel_button.configure(state='normal')
        for c in self.controls: c.configure(state='disabled')
        self.update_analysis_controls()
        def worker():
            try: self.events.put(('done',fn(),done))
            except InterruptedError as e: self.events.put(('cancelled',str(e)))
            except Exception as e: self.events.put(('error',str(e),traceback.format_exc()))
        threading.Thread(target=worker,daemon=True).start()

    def poll(self):
        try:
            while True:
                event=self.events.get_nowait()
                if event[0]=='progress':
                    self.status.set(event[1]); self.progress['value']=event[2]
                elif event[0] == 'background_bounds':
                    self.finish_background_bounds(*event[1:])
                elif event[0] in ('done','error','cancelled'):
                    self.busy=False;self.loading.stop();self.loading.pack_forget(); self.cancel_button.configure(state='disabled')
                    for c in self.controls: c.configure(state='normal')
                    self.issue_scope_box.configure(state='readonly');self.quality_scope_box.configure(state='readonly');self.trend_vehicle_box.configure(state='readonly')
                    self.update_analysis_controls()
                    if event[0]=='done':
                        self.progress['value']=100; event[2](event[1])
                    elif event[0]=='cancelled':
                        self.progress['value']=0;self.status.set(event[1])
                    else:
                        self.status.set('任务停止：'+event[1]); messagebox.showerror('任务未完成',event[1])
        except queue.Empty: pass
        self.poll_id=self.after(100,self.poll)

    def choose_files(self):
        paths=filedialog.askopenfilenames(initialdir=str(self.workspace.base), title='选择原始备份（可多选）',filetypes=[('Parquet 或下载 ZIP',('*.parquet','*.zip')),('所有文件','*.*')])
        if paths:
            self.add_analysis_files(paths)

    def add_analysis_files(self, paths):
        if self.busy:
            return
        existing = self.file_info[:]

        def run():
            incoming = inspect_inputs(paths, self.cancel, self.workspace.data)
            by_source = {(item.get('archive'), item['path']): item for item in [*existing, *incoming]}
            files = list(by_source.values())
            return files, review_analysis_inputs(files, self.workspace, self.cancel)

        def done(result):
            self.file_info, self.import_review = result
            self.paths = [item['path'] for item in self.file_info]
            self.update_file_list_button()
            self.windows.suggest_protocol(self.file_info)
            columns, scores, preferred = self.import_review
            target = preferred or next(iter(columns), None)
            candidates = scores.get(target, [])
            note = f'待处理：{len(self.file_info)} 个文件 / {sum(x["rows"] for x in self.file_info):,} 条原始记录。'
            if preferred:
                note += f' 报文字段：{preferred}。'
            if candidates:
                note += f' 试读匹配 {len(candidates)} 个协议候选。'
            (self.status if self.db else self.summary).set(note)
            self.show_info()

        self.status.set('正在读取文件结构并试读协议…')
        self.start_job(run, done)

    def use_protocol(self, path, group=None, *, bundled=False):
        protocol = core.load_protocol(path)
        key = self.workspace.import_legacy_protocol(protocol, bundled=bundled)
        if key is not None:
            self.select_protocol(key, group)

    def select_protocol(self,key,group=None):
        self.protocol_explicit=True
        entry=self.workspace.get('protocol',key)
        p=entry['protocol']
        self.protocol_selection=dict(key=key, line=entry['line'], header=entry['header'], group=group)
        if group is not None:
            pid,frequency=group
            p['messages']=[m for m in p.get('messages',[]) if str(m.get('protocol_id',''))==pid and m.get('frequency')==frequency]
            p['name']=p.get('name','')+f' · 协议 {pid} / {core.frequency_label(p, frequency)}'
        self.protocol=p
        signal_count = sum(len(message['signals']) for message in p.get('messages', []))
        self.protocol_label.set(f"新建分析协议：{p.get('name', '')} / {p.get('version', '')} / {signal_count:,} 个信号")
        if not self.db:
            self.active_protocol=p; self.decoder=core.Decoder(p,self.value_mode.get()); self.defs=core.signal_defs(p)
            self.chosen=[]; self.reset_catalog_filters(); self.refresh_catalog(); self.refresh_chosen()
        self.show_info()

    def show_protocol_comparison(self,old,new,old_group,new_group,old_label,new_label,parent):
        changes=protocol_compare.compare(old,new,old_group,new_group)
        win=tk.Toplevel(parent);win.title('协议组对比');win.geometry('1250x700');win.transient(parent)
        ttk.Label(win,text='旧：'+old_label+'\n新：'+new_label,padding=8,wraplength=1200).pack(fill='x')
        note=tk.StringVar();bar=ttk.Frame(win);bar.pack(fill='x',padx=8)
        tree=self.tree(win,[('kind','变化',65),('pid','协议 ID',90),('period','周期编码',80),('order','包序号',75),('id','信号 ID',100),('name','信号名称',200),('fields','变化属性',400)])
        page=[0]
        def refresh():
            tree.delete(*tree.get_children());start=page[0]*500
            for i,(key,kind,x,y) in enumerate(changes[start:start+500],start):
                fields='、'.join(k for k in sorted(x.keys()|y.keys()) if x.get(k)!=y.get(k) or (k in x)!=(k in y)) if kind=='修改' else '全部属性'
                tree.insert('','end',iid=str(i),values=(kind,key[0],key[1],key[2],key[3],(y or x).get('name',''),fields))
            note.set(f"新增 {sum(x[1]=='新增' for x in changes):,} · 删除 {sum(x[1]=='删除' for x in changes):,} · 修改 {sum(x[1]=='修改' for x in changes):,} · 第 {page[0]+1}/{max(1,(len(changes)+499)//500)} 页；选中查看完整差异")
        def move(delta):page[0]=max(0,min(max(0,(len(changes)-1)//500),page[0]+delta));refresh()
        ttk.Button(bar,text='上一页',command=lambda:move(-1)).pack(side='left');ttk.Button(bar,text='下一页',command=lambda:move(1)).pack(side='left');ttk.Label(bar,textvariable=note).pack(side='left',padx=10)
        detail=tk.Text(win,height=10,wrap='word');detail.pack(fill='x',padx=8,pady=8)
        def selected(event):
            ids=tree.selection()
            if not ids:return
            key,kind,x,y=changes[int(ids[0])];lines=[]
            for k in sorted(x.keys()|y.keys()):
                if kind!='修改' or x.get(k)!=y.get(k) or (k in x)!=(k in y):
                    lines.append(f'{k}\n  旧：'+(protocol_compare.describe(x[k]) if k in x else '（不存在）')+'\n  新：'+(protocol_compare.describe(y[k]) if k in y else '（不存在）'))
            self.set_text(detail,'\n'.join(lines))
        tree.bind('<<TreeviewSelect>>',selected);refresh()

    def start_import(self):
        if not self.paths: messagebox.showinfo('导入文件','请先导入 Parquet 文件'); return
        common = sorted(set.intersection(*(set(name for name, kind in item['columns'] if 'binary' in kind)
                                           for item in self.file_info)))
        if not common:
            lines = [f"{Path(item['path']).name} · " + ('、'.join(name for name, kind in item['columns']
                     if 'binary' in kind) or '无二进制列') for item in self.file_info]
            messagebox.showerror('没有共同的报文字段', '\n'.join(lines), parent=self)
            return
        _, scores, preferred = self.import_review or (common, {}, common[0] if len(common) == 1 else None)
        expected = self.windows.archive_protocol(self.file_info)
        selection = self.protocol_selection or {}
        has_archive = any(item.get('archive') for item in self.file_info)
        stored = self.workspace.get('protocol', expected) if expected else None
        exact = (stored and selection.get('key') == expected and selection.get('group') is None
                 and core.protocol_digest(self.protocol) == core.protocol_digest(stored['protocol']))
        if (not preferred or (has_archive and not exact)
                or (self.import_review is not None and not self.protocol_explicit and not exact)):
            picked = self.confirm_import_options(common, scores, preferred, expected)
            if picked is None:
                return
            column, key = picked
            if key:
                self.select_protocol(key)
        else:
            column = preferred
        self.build_batch(column,self.file_info)

    def confirm_import_options(self, columns, scores, preferred, expected):
        from tkinter.simpledialog import Dialog
        owner = self

        class ImportOptions(Dialog):
            def body(self, parent):
                self.result = None
                self.column = tk.StringVar(value=preferred or ('data' if 'data' in columns else columns[0]))
                self.option = tk.StringVar()
                self.choices = {}
                current = owner.protocol.get('name') or '仅包头'
                self.current_label = f"当前协议 · {current} / {owner.protocol.get('version', '')}"
                ttk.Label(parent, text='报文字段').pack(anchor='w')
                box = ttk.Combobox(parent, textvariable=self.column, values=columns, state='readonly', width=62)
                box.pack(fill='x', pady=(2, 8))
                ttk.Label(parent, text='解析协议').pack(anchor='w')
                self.protocol_box = ttk.Combobox(parent, textvariable=self.option, state='readonly', width=62)
                self.protocol_box.pack(fill='x', pady=(2, 8))
                ttk.Label(parent, text='试读只能识别候选。请核对数据实际使用的协议版本。',
                          wraplength=480).pack(anchor='w')
                for path, query in archive_queries(owner.file_info).items():
                    header = query.get('header') or {}
                    ttk.Label(parent, text=f"{Path(path).name} · {header.get('name') or '包头未记录'} "
                              f"{header.get('version') or ''}", wraplength=480).pack(anchor='w')
                box.bind('<<ComboboxSelected>>', self.reload)
                self.reload()
                return box

            def reload(self, _event=None):
                self.choices = {self.current_label: None}
                candidates = scores.get(self.column.get(), ())
                self.reviewed_digests = {}
                for key, name, version, matched, total, digest in candidates:
                    self.reviewed_digests[key] = digest
                    prefix = '下载清单匹配 · ' if key == expected else ''
                    self.choices[f'{prefix}{name} / {version} · {matched}/{total} 条 [{key[:8]}]'] = key
                exact_label = next((label for label, key in self.choices.items() if expected and key == expected), None)
                if expected and exact_label is None:
                    document = owner.workspace.get('protocol', expected, {}).get('protocol')
                    if document:
                        exact_label = f"下载清单匹配 · {document.get('name', '')} / {document.get('version', '')}"
                        self.choices[exact_label] = expected
                self.protocol_box.configure(values=[*self.choices, '打开完整协议库…'])
                suggested = next((label for label, key in self.choices.items() if key), None)
                if exact_label:
                    self.option.set(exact_label)
                elif owner.protocol_explicit or not candidates:
                    self.option.set(self.current_label)
                else:
                    self.option.set(suggested if len(candidates) == 1 else '')

            def validate(self):
                label = self.option.get()
                if not label:
                    messagebox.showinfo('请选择协议版本', '多个协议版本均能识别试读数据，请核对并选择版本。', parent=self)
                    return False
                key = self.choices.get(label)
                if key in self.reviewed_digests:
                    entry = owner.workspace.get('protocol', key)
                    if not entry or core.protocol_digest(entry['protocol']) != self.reviewed_digests[key]:
                        messagebox.showinfo('协议版本已变化', '请关闭窗口并重新添加文件试读，或打开完整协议库核对当前版本。', parent=self)
                        return False
                return True

            def apply(self):
                self.result = (self.column.get(), self.choices.get(self.option.get()))
                if self.option.get() == '打开完整协议库…':
                    self.result = None
                    owner.after_idle(owner.windows.choose_analysis_protocol)

        return ImportOptions(self, title='确认报文字段与分析协议').result

    def build_batch(self,column,files,key=None):
        protocol=copy.deepcopy(self.protocol)
        self.status.set('开始备份并建立本地分析…')
        def progress(text,value):
            self.events.put(('progress',text,value))
        def run():
            return self.workspace.new_batch(files,column,protocol,self.cancel,progress,
                                            selection=self.protocol_selection,key=key)
        def done(result):
            self.load_analysis(result[0], scan_bounds=result[1]['state'] == '完成')
            self.status.set(f"{result[1]['state']} · 分析已保存：{result[0].parent.name}")
            self.show_protocol_match()
        self.start_job(run,done)

    def show_protocol_match(self):
        if not self.db:return
        counts=dict(self.db.execute("SELECT status,count(*) FROM packets WHERE status IN ('协议未匹配','车辆未匹配') GROUP BY status").fetchall())
        total=self.db.execute('SELECT count(*) FROM packets').fetchone()[0]
        details='\n'.join(f'{name}：{counts.get(name,0):,} 条' for name in ('车辆未匹配','协议未匹配'))
        if total and sum(counts.values()) == total:
            messagebox.showwarning('全部报文未匹配', f'共 {total:,} 条报文\n{details}\n请核对线路、车辆映射和协议版本。', parent=self)

    def choose_analysis(self, parent=None):
        parent = parent or self
        path = filedialog.askopenfilename(parent=parent, title='导入分析', initialdir=str(self.workspace.base),
                                          filetypes=[('离线分析文件','*.railview')])
        if not path:
            return False
        try:
            self.load_analysis(path)
        except Exception as exc:
            messagebox.showerror('无法打开分析',str(exc),parent=parent)
            return False
        return True

    def load_analysis(self,path, *, scan_bounds=False):
        self.show_page('数据分析')
        db=core.open_db(path); meta=core.metadata(db)
        self.cancel_background_bounds()
        if self.db:
            self.discard_issue_scan();self.discard_quality();self.db.close()
        self.issue_category=None;self.base_where='1=1';self.base_args=[];self.issue_scope.set('全部数据')
        self.db=db; self.db_path=path; self.active_protocol=meta['protocol']
        self.trend_scope_signature = None
        self.source_numbers={x['path']:i+1 for i,x in enumerate(meta.get('sources',[]))}
        self.decoder=core.Decoder(self.active_protocol,self.value_mode.get()); self.defs=core.signal_defs(self.active_protocol)
        self.chosen=[]; self.page_no=0; self.current_id=None; self.trace_data={}; self.draw_chart()
        vehicles=[r[0] for r in db.execute('SELECT DISTINCT train FROM packets WHERE train IS NOT NULL ORDER BY train')]
        self.train_box['values']=['']+vehicles
        self.trend_vehicle_box['values']=vehicles;self.trend_vehicle.set(vehicles[0] if len(vehicles) == 1 else '')
        self.visible_protocols={x['protocol_id'] for x in self.active_protocol.get('vehicle_mapping',{}).values() if x.get('vehicle_code') in vehicles}
        self.freq_box['values']=['']+[str(r[0]) for r in db.execute('SELECT DISTINCT frequency FROM packets WHERE frequency IS NOT NULL ORDER BY frequency')]
        counts=db.execute('SELECT count(*),min(time),max(time) FROM packets').fetchone()
        snapshot = self.active_protocol
        protocol = ' / '.join(str(snapshot[key]) for key in ('name', 'version') if snapshot.get(key)) or '—'
        self.analysis_total = counts[0]
        self.analysis_summary = (Path(path).name, protocol,
                                 f"{counts[1] or '—'} ～ {counts[2] or '—'}", meta.get('state','未知'))
        self.start_picker.default=counts[1]; self.end_picker.default=counts[2]
        self.search.set(''); self.reset_catalog_filters(); self.refresh_catalog(); self.refresh_chosen(); self.reset_filter()
        self.show_info();self.tabs.select(self.info_tab);self.update_analysis_controls()
        self.queue_background_bounds(scan_bounds)

    def cancel_background_bounds(self):
        if self.bounds_job:
            self.bounds_job['cancel'].set()
        self.cancel_bounds_button.state(['disabled'])

    def queue_background_bounds(self, scan_missing):
        job = {'cancel': threading.Event(), 'path': self.db_path, 'scan_missing': scan_missing}
        self.bounds_job = job
        self.bounds_workers.append(job)
        if scan_missing:
            self.cancel_bounds_button.state(['!disabled'])

        def work():
            result, error = None, None
            try:
                result = issues.cached_all_bounds(job['path'], self.workspace.data / 'bounds-cache',
                                                  job['cancel'], scan_missing=scan_missing)
            except InterruptedError:
                pass
            except Exception as exc:
                error = str(exc)
            job['result'] = result
            self.events.put(('background_bounds', job, error))

        threading.Thread(target=work, daemon=True).start()

    def finish_background_bounds(self, job, error):
        result = job.get('result')
        current = job is self.bounds_job
        if current and not job['cancel'].is_set() and self.busy:
            self.after(150, lambda: self.finish_background_bounds(job, error))
            return
        self.bounds_workers = [worker for worker in self.bounds_workers if worker is not job]
        if current:
            self.bounds_job = None
            self.cancel_bounds_button.state(['disabled'])
        if not current or job['cancel'].is_set() or self.issue_scope.get() != '全部数据':
            if result:
                Path(result['path']).unlink(missing_ok=True)
            return
        if error:
            self.status.set('后台越界检查未完成：' + error)
        if not result:
            return
        try:
            self.discard_issue_scan()
            issues.attach_scan(self.db, result['path'])
        except (OSError, sqlite3.Error) as exc:
            Path(result['path']).unlink(missing_ok=True)
            self.status.set(f'无法加载后台越界检查结果：{exc}')
            return
        self.issue_scan_path = result['path']
        self.issue_scan_result = result
        self.issue_scan_signature = self.scan_signature('all_bounds')
        self.refresh_issue_summary()

    def reset_filter(self):
        for v in (self.train,self.frequency,self.start,self.end): v.set('')
        self.only_bad.set(False); self.apply_filter()

    def apply_filter(self):
        if not self.db:return
        try:base,args=core.filters([v for v in self.train.get().split(',') if v],[v for v in self.frequency.get().split(',') if v],self.start.get().strip(),self.end.get().strip(),False)
        except Exception as e:messagebox.showerror('筛选条件',str(e));return
        if (base,tuple(args))!=(self.base_where,tuple(self.base_args)):
            if self.issue_scope.get()=='当前车辆/频率/时间':self.discard_issue_scan()
            if self.quality_signature and self.quality_signature[0]=='当前车辆/频率/时间':self.discard_quality()
        self.base_where,self.base_args=base,args;self.issue_category=None
        self.rebuild_issue_query();self.page_no=0;self.trace_data={};self.draw_chart();self.refresh_page();self.refresh_issue_summary()

    def refresh_trend_vehicles(self):
        values = [row[0] for row in self.db.execute(
            f'SELECT DISTINCT train FROM packets WHERE ({self.where}) AND train IS NOT NULL ORDER BY train', self.args)]
        if tuple(self.trend_vehicle_box['values']) != tuple(values):
            self.trend_vehicle_box['values'] = values
        if self.trend_vehicle.get() not in values:
            self.trend_vehicle.set(values[0] if len(values) == 1 else '')

    def sort_packets(self,key):
        self.sort_desc=not self.sort_desc if self.sort_key==key else False
        self.sort_key=key; self.page_no=0; self.refresh_page()
        self.status.set(f'全量排序：{key} / '+('降序' if self.sort_desc else '升序'))

    def move_page(self,delta):
        if not self.db: return
        self.page_no=max(0,min(max(0,(self.total-1)//200),self.page_no+delta)); self.refresh_page()

    def refresh_page(self):
        if not self.db: return
        self.total,rows=core.page(self.db,self.where,self.args,self.page_no,sort=self.sort_key,descending=self.sort_desc)
        if hasattr(self, 'analysis_summary'):
            name, protocol, dates, state = self.analysis_summary
            self.summary.set(f'{name}  |  {self.total:,} / {self.analysis_total:,} 个报文  |  {protocol}  |  {dates}  |  {state}')
        signature = (self.db_path, self.where, tuple(self.args))
        if getattr(self, 'trend_scope_signature', None) != signature:
            self.refresh_trend_vehicles()
            self.trend_scope_signature = signature
        self.packet_tree.delete(*self.packet_tree.get_children())
        for key,label in self.packet_headings.items():
            self.packet_tree.heading(key,text=label+(' ▼' if self.sort_desc else ' ▲') if key==self.sort_key else label)
        for r in rows:
            self.packet_tree.insert('', 'end',iid=str(r['id']),values=[r['id'],f"F{self.source_numbers.get(r['source'],0):03d} · {Path(r['source']).name}",r['row_no'],r['time'] or '时间无效',r['train'] or '—',r['frequency'] if r['frequency'] is not None else '—',r['payload_length'] or 0,r['status']])
        self.page_label.set(f'共 {self.total:,} 条 / 第 {self.page_no+1}/{max(1,math.ceil(self.total/200))} 页 · 每页 200 条')
        if rows:
            self.packet_tree.selection_set(str(rows[0]['id'])); self.packet_tree.see(str(rows[0]['id']))
        else:
            self.current_id=None; self.raw=b''; self.field_tree.delete(*self.field_tree.get_children()); self.set_text(self.hex,''); self.packet_note.set('此筛选范围内没有报文。')

    @staticmethod
    def value_text(v):
        if not v: return '—'
        text=str(v.get('display') or v.get('value',''))
        if v.get('label'): text+=' '+v['label']
        return text

    def select_packet(self,event=None):
        if self.busy or not self.db: return
        ids=self.packet_tree.selection()
        if ids: self.show_packet(int(ids[0]))

    def change_value_mode(self):
        if not self.issue_scan_result or self.issue_scan_result.get('kind')!='all_bounds':self.discard_issue_scan()
        self.rebuild_issue_query();self.refresh_issue_summary()
        self.decoder=core.Decoder(self.active_protocol,self.value_mode.get())
        self.trace_data={};self.draw_chart();self.refresh_page()
        if self.current_id is not None:self.show_packet(self.current_id)
        self.status.set('已切换信号值类型；请重新计算趋势。')

    def show_packet(self,pid):
        r=self.db.execute('SELECT * FROM packets WHERE id=?',(pid,)).fetchone()
        if r is None: return
        self.current_id=pid
        try:self.raw=zlib.decompress(r['raw'])
        except (zlib.error,TypeError) as exc:
            self.raw=None;self.current_vals={};self.field_tree.delete(*self.field_tree.get_children());self.set_text(self.hex,'')
            self.packet_note.set('该报文在分析文件中的原始数据无法解压：'+str(exc)+'。请检查分析文件或使用源文件重新建立分析。')
            return
        vals,errors=self.decoder.decode(self.raw,self.chosen); self.current_vals=vals
        selected_errors=('所选信号异常：'+'; '.join(errors[:5])+('；其余请查看字段列表' if len(errors)>5 else '')) if errors else ''
        notes=[x for x in (r['error'],selected_errors) if x]
        if self.issue_scan_result and self.issue_scan_result.get('kind')=='all_bounds':
            scan=self.db.execute('SELECT details FROM issue_scan.errors WHERE packet_id=?',(pid,)).fetchone()
            if scan:notes.append('全部信号越界检查：'+scan['details'])
        fallback=('报文标记为'+str(r['status'])+'，未记录具体原因。') if r['status'] in issues.PACKET_STATUSES else '已识别包头与包尾；校验码未验证。'
        if 'hdfs_source' in r.keys() and r['hdfs_source']:
            notes.insert(0,f"HDFS 原始行 {r['hdfs_row']} · {r['hdfs_source']}")
        self.packet_note.set('\n'.join(notes) if notes else fallback)
        self.field_tree.delete(*self.field_tree.get_children())
        for index,(name,value) in enumerate(core.header_details(self.raw,self.active_protocol.get('format','sz12'))):
            key=f'header:{index}'; self.current_vals[key]=value
            self.field_tree.insert('','end',iid=key,tags=('header',),values=[name,'',value['value'],value['raw'],f"{value['offset']}..{value['offset']+value['length']-1}",''])
        for fid in self.chosen:
            if fid.startswith('@'): continue
            f=self.decoder.fields.get(fid,{})
            v=vals.get(fid)
            err=next((x for x in errors if x.startswith(fid+':')),None)
            self.field_tree.insert('','end',iid=fid,tags=('signal',),values=[f.get('name',fid),f.get('name_en',''),self.value_text(v) if not err else '解析异常',str(v.get('raw',''))[:100] if v else (err or '不匹配此报文'),f"{v['offset']}..{v['offset']+v['length']-1}" if v else '—',f.get('unit','') if self.value_mode.get()=='parsed' else ''])
        lines=[]
        for pos in range(0,len(self.raw),16):
            b=self.raw[pos:pos+16]
            lines.append(f'{pos:06X}  '+b.hex(' ').upper().ljust(47)+'  '+''.join(chr(x) if 32<=x<127 else '.' for x in b))
        self.set_text(self.hex,'\n'.join(lines))

    def highlight_field(self,event=None):
        self.hex.tag_remove('field','1.0','end')
        selected=self.field_tree.selection()
        if not selected: return
        v=getattr(self,'current_vals',{}).get(selected[0])
        if not v: return
        for pos in range(v['offset'],v['offset']+v['length']):
            line,col=pos//16+1,8+(pos%16)*3
            self.hex.tag_add('field',f'{line}.{col}',f'{line}.{col+2}')
        self.hex.see(f"{v['offset']//16+1}.0")

    def reset_catalog_filters(self):
        self.catalog_filters.populate(self.active_protocol.get('messages', []), self.active_protocol)
        for key in ('frequency','protocol_id'):
            choices=list(self.catalog_filters.boxes[key]['values'])
            preferred=next((x for x in choices[1:] if key=='protocol_id' and self.visible_protocols and x in self.visible_protocols),None)
            self.catalog_filters.vars[key].set(preferred or (choices[1] if len(choices)>1 else '全部'))
        for key in ('package_order','location','subsystem'): self.catalog_filters.vars[key].set('全部')
        self.catalog_filters.minimum.set('');self.catalog_filters.maximum.set('');self.catalog_page=0

    def move_catalog(self,delta):
        self.catalog_page=max(0,self.catalog_page+delta); self.refresh_catalog()

    def sort_catalog(self,key):
        self.catalog_desc=not self.catalog_desc if self.catalog_sort==key else False
        self.catalog_sort=key; self.refresh_catalog()

    def search_catalog(self):
        self.catalog_page = 0
        self.refresh_catalog()

    def refresh_catalog(self):
        if not hasattr(self,'catalog'): return
        text=self.search.get().lower().strip()
        self.catalog.delete(*self.catalog.get_children()); shown=0; matched=0
        self.catalog_filters.populate(self.active_protocol.get('messages', []), self.active_protocol)
        items=[];header_ids={h['id'] for h in core.HEADER_SIGNALS}
        for f in self.defs:
            if f['id'] in header_ids:continue
            m=self.decoder.groups.get(f['id'],{})
            if not m:
                restricted=any(self.catalog_filters.vars[k].get() not in ('','全部') for k in ('package_order','location','subsystem'))
                if restricted or self.catalog_filters.minimum.get().strip() or self.catalog_filters.maximum.get().strip(): continue
            try:
                if m and not self.catalog_filters.accepts(m,f): continue
            except ValueError as e:
                self.catalog_note.set(str(e)); return
            if self.visible_protocols and not self.all_protocols.get() and m.get('protocol_id') and m['protocol_id'] not in self.visible_protocols: continue
            hay=' '.join(str(f.get(k,'')) for k in ('name','name_en','id','location','subsystem','remark'))+' '+str(m.get('protocol_id',''))
            if text and text not in hay.lower(): continue
            items.append((f.get('name',f['id']),m.get('protocol_id','包头'),f['id'],f.get('location',''),f.get('source_type',f['type']),f.get('byte_offset','—'),f.get('bit_offset','—'),f.get('unit',''),m.get('package_order','—'),f.get('subsystem',''),f.get('remark','')))
        matched=len(items)
        if self.catalog_sort:
            items=sorting.ordered(items,list(self.catalog['columns']).index(self.catalog_sort),self.catalog_sort in ('pid','id','offset','bit','order'),self.catalog_desc)
        sorting.headings(self.catalog,self.catalog_labels,self.catalog_sort,self.catalog_desc)
        self.catalog_page=min(self.catalog_page,max(0,(matched-1)//500))
        for row in items[self.catalog_page*500:(self.catalog_page+1)*500]: self.catalog.insert('','end',iid=row[2],values=row)
        self.catalog_note.set(f'匹配 {matched:,} 个 · 第 {self.catalog_page+1}/{max(1,(matched+499)//500)} 页')

    def refresh_chosen(self):
        if self.issue_scan_result and self.issue_scan_signature!=self.scan_signature():
            self.discard_issue_scan();self.rebuild_issue_query();self.refresh_issue_summary()
        self.chosen_list.delete(0,'end')
        self.chart_ids=[]; labels=[]
        for fid in self.chosen:
            f=self.decoder.fields.get(fid,{})
            label=f"{f.get('name',fid)} [{fid}]"
            self.chosen_list.insert('end',label); self.chart_ids.append(fid); labels.append(label)
        self.trend_ids=self.chosen[:32]
        self.chart_signal.set(f'已选 {len(self.trend_ids)} 个信号')

    def save_signal_preset(self):
        if not self.chosen:messagebox.showinfo('保存组合','请先添加关注信号');return
        from tkinter.simpledialog import Dialog
        class NameDialog(Dialog):
            def body(self,parent):
                self.minsize(520,160)
                ttk.Label(parent,text='请输入组合名称：').pack(anchor='w',pady=(6,8))
                self.entry=ttk.Entry(parent,width=60);self.entry.pack(fill='x',expand=True,padx=4,pady=(0,8))
                return self.entry
            def apply(self):self.result=self.entry.get()
        name=NameDialog(self,title='保存信号组合').result
        if name is None:return
        try:
            self.preset_store.save(name,self.active_protocol,self.chosen)
            self.status.set('已保存信号组合：'+name.strip())
        except Exception as exc:messagebox.showerror('无法保存组合',str(exc),parent=self)

    def apply_signal_preset(self,key):
        data=self.preset_store.read(key)
        ids=presets.resolve(data,self.active_protocol,self.decoder.fields)
        headers={h['id'] for h in core.HEADER_SIGNALS};removed=[fid for fid in ids if fid in headers]
        ids=[fid for fid in ids if fid not in headers]
        self.chosen=ids;self.trace_data={};self.draw_chart();self.refresh_chosen();self.refresh_page()
        self.status.set('已加载信号组合：'+data['name'])
        if removed:
            names='、'.join(h['name'] for h in core.HEADER_SIGNALS if h['id'] in removed)
            messagebox.showinfo('信号组合提示',f'旧组合包含包头字段：{names}。已跳过，业务信号已加载；原组合文件未修改。' if ids else f'旧组合仅包含包头字段：{names}。当前没有可加载的业务信号；原组合文件未修改。',parent=self)

    def manage_signal_presets(self):
        win=tk.Toplevel(self);win.title('信号组合');win.geometry('760x450');win.transient(self);win.grab_set()
        ttk.Label(win,text='组合与保存时的协议快照绑定；切换协议后请使用对应组合。',padding=8).pack(anchor='w')
        listing=tk.Listbox(win,font=('Microsoft YaHei UI',10),exportselection=False);listing.pack(fill='both',expand=True,padx=8)
        note=tk.StringVar();ttk.Label(win,textvariable=note,wraplength=700,padding=8).pack(fill='x')
        rows=[]
        def refresh():
            nonlocal rows
            rows,errors=self.preset_store.listing();listing.delete(0,'end')
            current=presets.protocol_digest(self.active_protocol)
            for key,data in rows:
                tag='当前协议' if data['protocol_sha256']==current else '协议不同'
                listing.insert('end',f"{data['name']}  ·  {data.get('protocol_name','')} / {data.get('protocol_version','')}  ·  {len(data['ids'])} 个信号  ·  {tag}")
            note.set(('无法读取部分组合：'+errors[0]) if errors else f'共 {len(rows)} 个组合')
        def selected():
            choice=listing.curselection()
            return rows[choice[0]] if choice else None
        def apply():
            row=selected()
            if not row:return
            try:self.apply_signal_preset(row[0]);win.destroy()
            except Exception as exc:messagebox.showerror('无法加载组合',str(exc),parent=win)
        def update():
            row=selected()
            if not row:return
            if not self.chosen:messagebox.showinfo('更新组合','请先添加关注信号',parent=win);return
            if not messagebox.askyesno('更新组合','使用当前关注信号替换该组合？',parent=win):return
            try:self.preset_store.save(row[1]['name'],self.active_protocol,self.chosen,row[0]);refresh()
            except Exception as exc:messagebox.showerror('无法更新组合',str(exc),parent=win)
        def delete():
            row=selected()
            if not row:return
            if not messagebox.askyesno('删除组合','确定删除所选信号组合？',parent=win):return
            try:self.preset_store.delete(row[0]);refresh()
            except Exception as exc:messagebox.showerror('无法删除组合',str(exc),parent=win)
        bar=ttk.Frame(win,padding=8);bar.pack(fill='x')
        for text,command in [('加载',apply),('用当前关注更新',update),('删除',delete)]:ttk.Button(bar,text=text,command=command).pack(side='left',padx=4)
        listing.bind('<Double-Button-1>',lambda e:apply());refresh()

    def add_chosen(self):
        if self.busy or not self.db:
            return
        selected=self.catalog.selection()
        if len(set(self.chosen)|set(selected))>32:
            messagebox.showinfo('关注信号','最多关注 32 个信号；可分批选择和导出。'); return
        self.chosen+= [fid for fid in selected if fid not in self.chosen]
        self.trace_data={};self.draw_chart();self.refresh_chosen(); self.refresh_page()

    def remove_chosen(self):
        if self.busy or not self.db:
            return
        remove=set(self.chosen_list.curselection()); self.chosen=[f for i,f in enumerate(self.chosen) if i not in remove]
        self.trace_data={};self.draw_chart();self.refresh_chosen(); self.refresh_page()

    def show_chosen_trends(self):
        if not self.db or self.busy:
            return
        selected = self.chosen_list.curselection()
        self.trend_ids = [self.chosen[i] for i in selected] if selected else list(self.chosen)
        if not self.trend_ids:
            self.status.set('请先添加关注信号。')
            return
        self.chart_signal.set(f'已选 {len(self.trend_ids)} 个信号')
        self.invalidate_trend_export()
        self.tabs.select(self.trends_tab)
        if self.trend_vehicle.get():
            self.plot()
        else:
            self.trend_vehicle_box.focus_set()

    def plot(self):
        if not self.db: return
        vehicle=self.trend_vehicle.get().strip()
        if not vehicle:messagebox.showinfo('趋势车辆','请选择一辆车');return
        if vehicle not in self.trend_vehicle_box['values']:
            messagebox.showinfo('趋势车辆','所选车辆不在当前筛选范围内');return
        ids=list(self.trend_ids)
        if not ids: messagebox.showinfo('趋势信号','请先选择趋势信号'); return
        path=self.db_path; where,args='('+self.where+') AND train=?',list(self.args)+[vehicle]; mode=self.value_mode.get();scan_path=self.issue_scan_path if self.issue_category in ('bounds','other') else None
        self.invalidate_trend_export()
        def run():
            db=issues.open_with_scan(path,scan_path)
            try:
                return trends.collect(db,ids,where,args,self.cancel,lambda n,t:self.events.put(('progress',f'计算多信号趋势 {n:,}/{t:,}',100*n/max(1,t))),mode=mode)
            finally: db.close()
        def done(result):
            self.trace_data,stats=result
            if self.trace_data:self.chart_navigation.pack(fill='x',before=self.chart.master)
            else:self.chart_navigation.pack_forget()
            if stats['numeric']>0:
                self.trend_export=(path,where,args,ids,mode,scan_path)
                self.update_analysis_controls()
            self.chart.set_data(self.trace_data,self.chart_fields(),stats.get('gaps'),self.active_protocol)
            self.chart_note.set(f"{len(ids)} 个信号 / {len(self.trace_data)} 条曲线 · 报文 {stats['rows']:,} · 有效信号点 {stats['numeric']:,} · 无有效值 {stats['missing']:,} · 解析异常 {stats['errors']:,}。连线连接有效采样点，悬浮显示实际采样。")
            unavailable = [self.decoder.fields[fid].get('name', fid) for fid in ids
                           if not any(key[0] == fid for key in self.trace_data)]
            failed = [self.decoder.fields[fid].get('name', fid) for fid in ids
                      if any(key[0] == fid for key in self.trace_data)
                      and not any(key[0] == fid and any(point[1] is not None for point in points)
                                  for key, points in self.trace_data.items())]
            notes = []
            if unavailable:
                notes.append('当前范围无采样：' + '、'.join(unavailable))
            if failed:
                notes.append('有报文但无有效值：' + '、'.join(failed))
            if notes:
                self.chart_note.set(self.chart_note.get() + '\n' + '\n'.join(notes))
            self.status.set(f"趋势完成 · 缓存命中 {stats.get('cache_hits',0):,} / 新计算 {stats.get('cache_misses',0):,}")
        self.start_job(run,done)

    def chart_fields(self):
        if self.value_mode.get()=='parsed':return self.decoder.fields
        return {k:{**f,'unit':''} for k,f in self.decoder.fields.items()}

    def draw_chart(self):
        if not self.trace_data and hasattr(self,'chart_navigation'):self.chart_navigation.pack_forget()
        self.invalidate_trend_export()
        self.chart.set_data(self.trace_data,self.chart_fields())

    def reset_zoom(self): self.chart.reset()

    def export(self):
        if not self.db or not self.trend_export or self.busy:return
        path,where,args,ids,mode,scan_path=self.trend_export
        target=filedialog.asksaveasfilename(defaultextension='.csv',filetypes=[('CSV','*.csv')],initialfile=('趋势信号_原始值.csv' if mode=='raw' else '趋势信号_解析后.csv'))
        if not target: return
        sources=core.metadata(self.db).get('sources',[])
        if Path(target).resolve()==Path(self.db_path).resolve() or Path(target).resolve() in [Path(x['path']).resolve() for x in sources]:
            messagebox.showerror('导出路径','不能覆盖原始数据或当前分析文件'); return
        temp=Path(target).with_name(Path(target).name+'.partial')
        if temp.exists(): messagebox.showerror('导出路径','存在同名 .partial 文件，请换一个导出名称'); return
        def run():
            db=issues.open_with_scan(path,scan_path)
            try:
                n=core.export_csv(db,temp,where,args,ids,self.cancel,lambda n:self.events.put(('progress',f'正在导出 {n:,} 行…',0)),mode=mode)
                temp.replace(target)
                return n
            finally: db.close()
        self.start_job(run,lambda n:self.status.set(f'已导出 {n:,} 行：{target}'))

    def update_raw_export_menu(self):
        single = bool(self.db and not self.busy and self.current_id is not None and self.raw is not None)
        self.raw_export_menu.entryconfigure(0, state='normal' if single else 'disabled')
        self.raw_export_menu.entryconfigure(1, state='normal' if self.db and not self.busy else 'disabled')

    def export_raw(self):
        if self.busy or not self.db or self.current_id is None:return
        if self.raw is None:
            messagebox.showerror('无法导出','该报文的原始数据无法解压，请使用源文件重新建立分析。');return
        target=filedialog.asksaveasfilename(defaultextension='.bin',filetypes=[('原始报文','*.bin')],initialfile=f'报文_{self.current_id}.bin')
        if not target: return
        sources=core.metadata(self.db).get('sources',[])
        protected=[Path(x['path']).resolve() for x in sources]+[Path(self.db_path).resolve()]
        if Path(target).resolve() in protected:
            messagebox.showerror('导出路径','不能覆盖原始数据或分析文件'); return
        Path(target).write_bytes(self.raw); self.status.set(f'已导出原始字节：{target}')

    def export_bundle(self):
        if self.busy or not self.db: return
        target=filedialog.asksaveasfilename(defaultextension='.zip',filetypes=[('原始报文包','*.zip')],initialfile='原始报文.zip')
        if not target: return
        protected=[Path(x['path']).resolve() for x in core.metadata(self.db).get('sources',[])]+[Path(self.db_path).resolve()]
        if Path(target).resolve() in protected: messagebox.showerror('导出路径','不能覆盖原始数据或分析文件'); return
        temp=Path(target).with_name(Path(target).name+'.partial')
        if temp.exists(): messagebox.showerror('导出路径','存在同名 .partial 文件，请更换名称'); return
        path=self.db_path; where,args=self.where,list(self.args);scan_path=self.issue_scan_path if self.issue_category in ('bounds','other') else None
        def run():
            db=issues.open_with_scan(path,scan_path)
            try:
                n=core.export_raw_bundle(db,temp,where,args,self.cancel,lambda n:self.events.put(('progress',f'导出原始报文 {n:,} 条…',0)))
                temp.replace(target); return n
            finally: db.close()
        self.start_job(run,lambda n:self.status.set(f'已导出 {n:,} 个原始包及边界索引：{target}'))

    @staticmethod
    def set_text(widget,text):
        widget.configure(state='normal'); widget.delete('1.0','end'); widget.insert('1.0',text); widget.configure(state='disabled')

    def update_file_list_button(self):
        self.file_count.set(f'已选 {len(self.file_info)} 个文件')
        self.file_list_button.state(['!disabled'] if self.file_info and not self.busy else ['disabled'])

    def manage_files(self):
        if self.busy or not self.file_info:
            return
        current = getattr(self, 'files_window', None)
        if current is not None and current.winfo_exists():
            current.lift()
            current.focus_set()
            return
        win = self.files_window = tk.Toplevel(self)
        win.title('待分析文件')
        win.geometry('950x400')
        win.transient(self)
        win.grab_set()
        listing=tk.Listbox(win,selectmode='extended',font=('Microsoft YaHei UI',10)); listing.pack(fill='both',expand=True,padx=8,pady=8)
        for i,x in enumerate(self.file_info,1): listing.insert('end',f"F{i:03d} | {x['rows']:,} 行 | {x['size']/1024**2:.1f} MB | {x['path']}")
        def remove():
            selected=set(listing.curselection()); self.file_info=[x for i,x in enumerate(self.file_info) if i not in selected]
            self.paths=[x['path'] for x in self.file_info]; win.destroy()
            self.import_review = None
            self.update_file_list_button()
            (self.status if self.db else self.summary).set(f'待处理：{len(self.paths)} 个文件 / {sum(x["rows"] for x in self.file_info):,} 行')
            if self.file_info:
                self.add_analysis_files([])
        ttk.Button(win,text='从待分析列表移除',command=remove).pack(pady=8)
        bind_action(listing, '<Delete>', remove)
        bind_action(win, '<Escape>', win.destroy)

    def current_analysis_disk(self):
        win=tk.Toplevel(self);win.title('文件和磁盘管理');win.geometry('850x420');win.transient(self)
        body=tk.Text(win,wrap='word',height=14);body.pack(fill='both',expand=True,padx=10,pady=10)
        def refresh():
            lines=[]
            if self.db_path:
                p=Path(self.db_path).resolve();cache=Path(str(p)+'.signals.sqlite');space=shutil.disk_usage(str(p.parent))
                lines.extend([f'分析文件：{p}',f'分析文件大小：{p.stat().st_size/1024**2:,.1f} MB',f'信号缓存：{cache}',f'缓存大小：{cache.stat().st_size/1024**2:,.1f} MB' if cache.exists() else '信号缓存：尚未建立',f'所在磁盘剩余：{space.free/1024**3:,.2f} GB', '', '缓存可重新生成。清理缓存不删除原始 Parquet、分析文件或协议。'])
            else:lines.append('请先打开分析文件，查看分析文件和缓存占用。')
            lines.extend(['',f'待分析文件：{len(self.file_info)} 个，合计 {sum(x["size"] for x in self.file_info)/1024**2:,.1f} MB'])
            self.set_text(body,'\n'.join(lines))
        def clear():
            if self.busy:messagebox.showinfo('清理缓存','任务运行期间不能清理，请等待任务结束。',parent=win);return
            if not self.db_path:return
            cache=Path(str(Path(self.db_path).resolve())+'.signals.sqlite')
            if not cache.exists():messagebox.showinfo('清理缓存','当前分析没有信号缓存。',parent=win);return
            if not messagebox.askyesno('清理信号缓存',f'清理 {cache.name}？下次查询时会重新生成。',parent=win):return
            try:
                db=sqlite3.connect(cache,timeout=1)
                try:db.execute('BEGIN EXCLUSIVE');db.execute('DELETE FROM values_cache');db.commit();db.execute('VACUUM')
                finally:db.close()
                refresh()
            except (OSError,sqlite3.Error) as e:messagebox.showerror('无法清理缓存',str(e),parent=win)
        ttk.Button(win,text='清理当前分析的信号缓存',command=clear).pack(pady=5);refresh()

    def show_info(self):
        if not hasattr(self,'info'): return
        text=''
        if self.db:
            meta=core.metadata(self.db)
            text=f"分析：{self.db_path}\n状态：{meta.get('state')}\n记录：{meta.get('rows_read'):,}\n协议：{meta['protocol'].get('name','')} / {meta['protocol'].get('version','')}\n\n源文件\n"
            for item in meta.get('sources',[]): text+=f"{item['path']}  ({item['rows']:,} 行)\n"
            counts=dict(self.db.execute("SELECT status,count(*) FROM packets WHERE status IN ('协议未匹配','车辆未匹配') GROUP BY status").fetchall())
            text+=f"\n协议匹配提示：车辆未匹配 {counts.get('车辆未匹配',0):,} 条；协议未匹配 {counts.get('协议未匹配',0):,} 条。匹配标识不能证明历史协议内容完全一致。"
            text+='\n原始报文保存在分析文件；信号缓存位于同目录 .signals.sqlite 文件。\n校验码未验证。'
            unsupported=meta['protocol'].get('unsupported_signal_ids',[])
            if unsupported:text+=f'\n该协议有 {len(unsupported)} 个信号的类型或脚本不受支持，解析时会明确显示异常。'
        self.set_text(self.info,text or '尚未打开分析文件')

    def close_app(self):
        self.cancel_background_bounds()
        if self.busy:
            self.cancel.set()
        if self.busy or self.bounds_workers:
            self.status.set('正在取消任务，保存已处理记录后关闭…')
            self.after(100, self.close_app)
            return
        if self.db:
            self.discard_issue_scan();self.discard_quality();self.db.close()
        self.windows.close()
        self.after_cancel(self.poll_id)
        self.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception: pass
    parser=argparse.ArgumentParser(); parser.add_argument('--db'); parser.add_argument('--smoke',action='store_true')
    args=parser.parse_args()
    app=App()
    path=BASE/'protocols'/'深圳12号线.json'
    if path.exists():
        try:
            app.workspace.import_headers()
            app.use_protocol(path, bundled=True)
            app.protocol_explicit=False
        except (OSError,ValueError,sqlite3.Error) as exc:
            messagebox.showerror('无法加载随附协议',str(exc),parent=app)
    if args.db: app.load_analysis(args.db)
    if args.smoke:
        app.after(1500,app.close_app)
    app.mainloop()


if __name__=='__main__': main()
