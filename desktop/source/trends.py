"""Shared-time offline trends. Hover reads full-resolution points, never display samples."""
import bisect
import math
import colorsys
from tkinter import ttk
import tkinter as tk
from datetime import datetime
import zlib
import core
from quality import is_time_gap
from cache import SignalCache

COLORS=['#1468ac','#d35400','#238443','#9639a6','#c52f45','#087f8c','#8a6513','#5b56b9',
        '#574438','#bd3b83','#387c61','#525b68','#8d4925','#4c83bc','#785099','#729028']

def curve_color(index):
    if index<len(COLORS): return COLORS[index]
    rgb=colorsys.hsv_to_rgb((index*.61803398875)%1,.65,.72)
    return '#'+''.join(f'{round(c*255):02x}' for c in rgb)

def is_digital(f):
    if f.get('display_kind') in ('analog','digital'): return f['display_kind']=='digital'
    return f.get('type')=='bool' or (f.get('type')=='bits_msb' and f.get('bit_length',99)<=2)

def collect(db,ids,where,args,cancel=None,progress=None,mode='parsed'):
    path=db.execute("PRAGMA database_list").fetchone()[2]
    cache=SignalCache(path,core.metadata(db)["protocol_sha256"],mode)
    try:
        result=_collect(db,ids,where,args,cancel,progress,cache,mode)
        result[1].update(cache_hits=cache.hits,cache_misses=cache.misses)
        return result
    finally: cache.close()

def _collect(db,ids,where,args,cancel=None,progress=None,cache=None,mode='parsed'):
    if not 1<=len(ids)<=32: raise ValueError('请选择 1 至 32 个趋势信号')
    decoder=core.Decoder(core.metadata(db)['protocol'],mode)
    count=db.execute('SELECT count(*) FROM packets WHERE '+where,args).fetchone()[0]
    traces={}; numeric=errors=missing=0
    previous={}; gaps={}
    for i,r in enumerate(db.execute('SELECT id,epoch_ms,train,frequency,raw FROM packets WHERE '+where+' ORDER BY epoch_ms,id',args)):
        if cancel and cancel.is_set(): raise InterruptedError('趋势计算已取消')
        if progress and i%1000==0: progress(i,count)
        if r['epoch_ms'] is None: continue
        group=(r['train'],r['frequency'])
        stamp=r['epoch_ms']
        last=previous.get(group)
        if last is not None and is_time_gap(group[1],stamp-last,protocol=decoder.protocol):
            gaps.setdefault(group,[]).append((last,stamp))
        previous[group]=stamp
        values,err=cache.decode(decoder,r['id'],lambda:zlib.decompress(r['raw']),ids)
        if i%1000==0: cache.commit()
        errors += len(err)
        failed = {message.split(': ', 1)[0] for message in err}
        # Other packet orders, frequencies and protocol versions do not sample this signal.
        for fid in ids:
            if fid not in values and fid not in failed:
                continue
            key = (fid, *group)
            value = values.get(fid, {}).get('value')
            if isinstance(value, (int, float)) and math.isfinite(value):
                numeric += 1
            else:
                value = None
                missing += 1
            traces.setdefault(key, []).append((stamp, value, r['id']))
            if numeric + missing > 1000000:
                raise ValueError('当前范围超过100万个信号点，请缩小时间范围或减少信号')
    return traces,{'rows':count,'numeric':numeric,'missing':missing,'errors':errors,'gaps':gaps}


class TimeGaps:
    def __init__(self, intervals):
        self.intervals=intervals
        self.starts=[start for start,_ in intervals]
        self.ends=[end for _,end in intervals]

    def overlapping(self, start, end):
        return self.intervals[bisect.bisect_right(self.ends,start):bisect.bisect_left(self.starts,end)]

    def at(self, stamp):
        index=bisect.bisect_left(self.starts,stamp)-1
        if index>=0 and stamp<self.ends[index]:
            return self.intervals[index]

class Series:
    def __init__(self,traces):
        self.traces=traces
        self.times={k:[p[0] for p in v] for k,v in traces.items()}
        self.timeline=sorted({p[0] for v in traces.values() for p in v})

    def at(self,t):
        if not self.timeline: return None,{}
        i=bisect.bisect_left(self.timeline,t)
        candidates=self.timeline[max(0,i-1):i+1]
        stamp=min(candidates,key=lambda x:abs(x-t))
        result={}
        for k,times in self.times.items():
            a,b=bisect.bisect_left(times,stamp),bisect.bisect_right(times,stamp)
            result[k]=self.traces[k][a:b]
        return stamp,result

def envelope(points,limit=1200):
    if len(points)<=limit: return points
    size=max(1,math.ceil(len(points)/(limit//4))); out=[]
    for i in range(0,len(points),size):
        chunk=points[i:i+size]
        valid=[p for p in chunk if p[1] is not None]
        if not valid:
            continue
        chosen={p[2]:p for p in (valid[0],min(valid,key=lambda x:x[1]),max(valid,key=lambda x:x[1]),valid[-1])}
        out.extend(sorted(chosen.values(),key=lambda x:(x[0],x[2])))
    return out

class TrendCanvas(tk.Canvas):
    def __init__(self,parent,on_packet=None,**kwargs):
        super().__init__(parent,bg='white',highlightthickness=0,**kwargs)
        self.legend_frame=ttk.Frame(self)
        self.legend=tk.Listbox(self.legend_frame,height=4,activestyle='none',font=('Microsoft YaHei UI',9))
        scroll=ttk.Scrollbar(self.legend_frame,command=self.legend.yview)
        self.legend.configure(yscrollcommand=scroll.set)
        horizontal=ttk.Scrollbar(self.legend_frame,orient='horizontal',command=self.legend.xview)
        self.legend.configure(xscrollcommand=horizontal.set)
        horizontal.pack(side='bottom',fill='x')
        scroll.pack(side='right',fill='y'); self.legend.pack(side='left',fill='both',expand=True)
        self.series=Series({}); self.fields={}; self.view=None; self.coords=[]
        self.show_gaps=False; self.gaps={}; self.protocol={}
        self.all_traces={};self.visible_keys=set();self.signal_colors={};self.box_zoom=False;self.last_stamp=None;self.last_values={}
        self.axis_mode='shared'; self.on_packet=on_packet; self.drag_start=None; self.pinned=False; self.hover_id=None
        self.bind('<Configure>',lambda e:self.redraw())
        self.bind('<Motion>',self.hover); self.bind('<Leave>',lambda e:self.leave())
        self.bind('<MouseWheel>',self.zoom); self.bind('<ButtonPress-1>',self.press)
        self.bind('<B1-Motion>',self.drag); self.bind('<ButtonRelease-1>',self.release)
        self.bind('<Double-Button-1>',self.open_packet)

    def set_data(self, traces, fields, gaps=None, protocol=None):
        self.protocol = protocol or {}
        self.all_traces=traces;self.visible_keys=set(traces);self.fields=fields;self.view=None;self.pinned=False
        self.gaps={group:TimeGaps(intervals) for group,intervals in (gaps or {}).items()}
        signals=list(dict.fromkeys(k[0] for k in traces));signals.sort(key=lambda f:is_digital(fields[f]))
        self.signal_colors={fid:curve_color(i) for i,fid in enumerate(signals)}
        self.series=Series(traces);self.last_stamp=None;self.last_values={};self.redraw()

    def set_show_gaps(self, enabled):
        self.show_gaps=enabled
        self.pinned=False
        self.redraw()

    def set_visible(self,keys):
        self.visible_keys=set(keys)&set(self.all_traces)
        self.series=Series({k:v for k,v in self.all_traces.items() if k in self.visible_keys})
        self.pinned=False;self.last_stamp=None;self.last_values={};self.redraw()

    def jump(self,stamp):
        if not self.series.timeline:return None
        actual,values=self.series.at(stamp)
        lo,hi=self.bounds();span=hi-lo
        self.set_range(actual-span/2,actual+span/2);self.redraw();self.pinned=True
        lo,hi=self.bounds();x=self.left+(actual-lo)/max(1,hi-lo)*(self.right-self.left)
        self.hover(type('Point',(),{'x':x,'y':20})(),True)
        return actual

    def bounds(self):
        t=self.series.timeline
        if not t: return (0,1)
        return self.view or (t[0],max(t[-1],t[0]+1))

    def reset(self): self.view=None; self.pinned=False; self.redraw()

    def redraw(self):
        self.delete('all'); self.coords=[]
        w, h = self.winfo_width(), self.winfo_height()
        legend_width = min(240, max(105, w // 4))
        self.left = legend_width + 70
        self.right = max(self.left + 10, w - 25)
        if not self.all_traces:
            self.configure(scrollregion=(0,0,w,h)); self.yview_moveto(0)
            self.create_text(w/2,h/2,text='选择多个关注信号后计算趋势\n模拟量与数字量分区，共用时间轴',fill='#637382',justify='center'); return
        keys=list(self.all_traces)
        signals=list(dict.fromkeys(k[0] for k in keys))
        if self.axis_mode!='independent':signals.sort(key=lambda f:is_digital(self.fields[f]))
        self.colors={k:self.signal_colors[k[0]] for k in keys}
        top=10
        groups=[(is_digital(self.fields[fid]),fid) for fid in signals] if self.axis_mode=='independent' else [(d,None) for d in dict.fromkeys(is_digital(self.fields[fid]) for fid in signals)]
        visible_signals = {key[0] for key in self.visible_keys}
        legends = {}
        for fid in signals:
            item = self.create_text(10, 0, anchor='nw', width=legend_width,
                                    text='● ' + self.fields[fid].get('name', fid),
                                    fill=self.signal_colors[fid] if fid in visible_signals else '#999999',
                                    font=('Microsoft YaHei UI', 8), tags='signal_legend')
            bounds = self.bbox(item)
            legends[fid] = (item, bounds[3] - bounds[1] + 4)
            self.tag_bind(item, '<Button-1>', lambda event, f=fid: self.toggle_signal(f))
        minimum = 140
        if self.axis_mode == 'independent':
            legend_height = sum(height for _, height in legends.values()) + 55
            minimum = max(minimum, math.ceil(legend_height / len(groups)))
        else:
            minimum = max(minimum, *(65 + sum(legends[f][1] for f in signals
                                          if is_digital(self.fields[f]) == digital) for digital, _ in groups))
        h=max(h,top+minimum*len(groups)+43); self.configure(scrollregion=(0,0,w,h))
        bottom=h-43; lane=(bottom-top)/max(1,len(groups)); lo,hi=self.bounds(); span=max(1,hi-lo)
        for row,(digital,only_fid) in enumerate(groups):
            relevant=[k for k in keys if is_digital(self.fields[k[0]])==digital and (only_fid is None or k[0]==only_fid)]
            y0=top+row*lane+12; y1=top+(row+1)*lane-13
            visible={}
            for k in relevant:
                if k not in self.visible_keys:continue
                ts=self.series.times[k]; a=bisect.bisect_left(ts,lo); b=bisect.bisect_right(ts,hi)
                visible[k]=self.series.traces[k][a:b]
            nums=[p[1] for ps in visible.values() for p in ps if p[1] is not None]
            ymin,ymax=((min(nums),max(nums)) if nums else (0,1))
            if digital: ymin=min(0,ymin); ymax=max(1,ymax)
            pad=.12 if digital else max((ymax-ymin)*.1,.01 if ymin!=ymax else 1)
            ymin-=pad; ymax+=pad
            self.create_rectangle(self.left if self.axis_mode=='independent' else 0,top+row*lane,w,top+(row+1)*lane,fill=('#ffffff' if self.axis_mode=='independent' else ('#f3f8fc' if digital else '#ffffff')),outline='#e2e7eb')
            if self.show_gaps:
                intervals=set()
                for group in {k[1:] for k in visible}:
                    if group in self.gaps:
                        intervals.update(self.gaps[group].overlapping(lo,hi))
                for start,end in intervals:
                    x0=self.left+(max(start,lo)-lo)/span*(self.right-self.left)
                    x1=self.left+(min(end,hi)-lo)/span*(self.right-self.left)
                    self.create_rectangle(x0,y0,x1,y1,fill='#fff1db',outline='',tags='data_gap')
            if self.axis_mode!='independent':self.create_text(10,y0,anchor='nw',text=('数字量' if digital else '模拟量'),font=('Microsoft YaHei UI',9,'bold'),fill='#354b5c')
            if self.axis_mode != 'independent':
                position = y0 + 23
                for fid in dict.fromkeys(k[0] for k in relevant):
                    item, height = legends[fid]
                    self.move(item, 0, position)
                    position += height
            for value in [ymin+pad,ymax-pad]:
                y=y1-(value-ymin)/(ymax-ymin)*max(1,y1-y0)
                self.create_line(self.left,y,self.right,y,fill='#e4e9ec')
                self.create_text(self.left-8,y,anchor='e',text=f'{value:.5g}',fill='#61717c')
            for k,ps in visible.items():
                prev=None; color=self.colors[k]
                for t,v,pid in envelope(ps):
                    if v is None: continue
                    x=self.left+(t-lo)/span*(self.right-self.left)
                    y=y1-(v-ymin)/(ymax-ymin)*max(1,y1-y0)
                    if prev:
                        if digital: self.create_line(prev[0],prev[1],x,prev[1],x,y,fill=color,width=1.5)
                        else: self.create_line(prev[0],prev[1],x,y,fill=color,width=1.5)
                    self.create_oval(x-2.5,y-2.5,x+2.5,y+2.5,fill=color,outline=color)
                    self.coords.append((x,y,pid)); prev=(x,y)
        if self.axis_mode=='independent':
            self.create_rectangle(0,0,self.left-50,h-43,fill='#f8fafb',outline='#e2e7eb')
            self.create_text(10,12,anchor='nw',text='信号图例',font=('Microsoft YaHei UI',9,'bold'),fill='#354b5c')
            position = 38
            for item, height in legends.values():
                self.move(item, 0, position)
                position += height
        self.tag_raise('signal_legend')
        for i in range(6):
            x=self.left+(self.right-self.left)*i/5; t=lo+span*i/5
            self.create_text(x,bottom+20,text=datetime.fromtimestamp(t/1000,core.TZ).strftime('%H:%M:%S\n%m-%d'),font=('Microsoft YaHei UI',8),fill='#637382')

    def toggle_signal(self,fid):
        keys={k for k in self.all_traces if k[0]==fid}
        self.set_visible(self.visible_keys-keys if keys & self.visible_keys else self.visible_keys|keys)

    def update_legend(self,values=None):
        position=self.legend.yview()[0]
        self.legend.delete(0,'end')
        for index,fid in enumerate(dict.fromkeys(k[0] for k in self.series.traces)):
            keys=[k for k in self.series.traces if k[0]==fid]
            name=self.fields[fid].get('name',fid)
            entries=[]
            for k in keys:
                label=f'车辆 {k[1]} / 频率 {k[2]}'
                if values is not None:
                    points=values.get(k,[])
                    value='本时刻无采样' if not points else ' / '.join('无有效值' if p[1] is None else f'{p[1]:.7g}' for p in points)
                    label+=f': {value} {self.fields[fid].get("unit","")}'
                entries.append(label)
            self.legend.insert('end',f'● {name}  |  '+'；'.join(entries))
            self.legend.itemconfigure(index,foreground=self.colors[keys[0]])
        self.legend.yview_moveto(position)

    def set_axis_mode(self,mode):
        self.axis_mode=mode; self.redraw()

    def time_at(self,x):
        lo,hi=self.bounds()
        return lo+max(0,min(1,(x-self.left)/max(1,self.right-self.left)))*(hi-lo)

    def hover(self,e,force=False):
        if self.drag_start or (self.pinned and not force): return
        if not self.series.timeline or not self.left<=e.x<=self.right: return
        pointer_time=self.time_at(e.x)
        active_gaps={}
        if self.show_gaps:
            for group in sorted({k[1:] for k in self.visible_keys} & self.gaps.keys()):
                interval=self.gaps[group].at(pointer_time)
                if interval:
                    active_gaps[group]=interval
        stamp,values=self.series.at(pointer_time)
        if active_gaps:
            stamp=pointer_time
            values={k:points for k,points in values.items() if k[1:] not in active_gaps and points and points[0][0]==stamp}
        self.last_stamp=stamp;self.last_values=values;self.delete('hover')
        lo,hi=self.bounds(); x=self.left+(stamp-lo)/max(1,hi-lo)*(self.right-self.left)
        visible_top=self.canvasy(0); visible_bottom=self.canvasy(self.winfo_height())
        self.create_line(x,visible_top+8,x,visible_bottom-20,fill='#596a78',dash=(4,3),tags='hover')
        self.create_polygon(x-5,visible_top+8,x+5,visible_top+8,x,visible_top+15,fill='#596a78',tags='hover')
        lines=[datetime.fromtimestamp(stamp/1000,core.TZ).strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]+('  [已固定]' if self.pinned else '')]
        self.hover_id=None
        for (train,frequency),(start,end) in active_gaps.items():
            start_text=datetime.fromtimestamp(start/1000,core.TZ).isoformat(sep=' ',timespec='milliseconds')[:23]
            end_text=datetime.fromtimestamp(end/1000,core.TZ).isoformat(sep=' ',timespec='milliseconds')[:23]
            lines.extend([f'数据中断 · 车辆 {train} / {core.frequency_label(self.protocol, frequency)} · {(end-start)/1000:.3f} 秒',
                          f'{start_text} ～ {end_text}'])
        for fid in dict.fromkeys(k[0] for k in values):
            entries=[]
            for k,points in values.items():
                if k[0]!=fid: continue
                text='本时刻无采样' if not points else ' / '.join('无有效值' if p[1] is None else f'{p[1]:.7g}' for p in points[:3])
                if points and self.hover_id is None: self.hover_id=points[0][2]
                entries.append(f'{k[1]}: {text}')
            if len(entries)<=3:
                lines.append(self.fields[fid].get('name',fid)+' · '+'；'.join(entries))
            else:
                lines.append(self.fields[fid].get('name',fid)+' · '+'；'.join(entries))
        lines.append('单击固定/解锁 · 双击打开报文 · 拖动平移 · 滚轮缩放')
        tx=min(max(5,e.x+15),max(5,self.winfo_width()-480)); ty=self.canvasy(min(max(5,e.y+12),max(5,self.winfo_height()-22*len(lines)-18)))
        item=self.create_text(tx+10,ty+8,text='\n'.join(lines),anchor='nw',font=('Microsoft YaHei UI',9),fill='#233746',tags='hover')
        box=self.bbox(item); bg=self.create_rectangle(box[0]-8,box[1]-6,box[2]+8,box[3]+6,fill='#fffde9',outline='#a4afb7',tags='hover'); self.tag_lower(bg,item)

    def leave(self):
        if not self.pinned: self.delete('hover')

    def press(self,e):
        if e.x<self.left:self.drag_start=None;self.moved=True;return
        self.drag_start=(e.x,self.bounds()); self.moved=False
    def drag(self,e):
        if not self.drag_start or not self.series.timeline: return
        x,(lo,hi)=self.drag_start
        if abs(e.x-x)<3 and not self.moved: return
        self.moved=True; self.pinned=False
        if self.box_zoom:
            self.delete('selection_box');self.create_rectangle(max(self.left,min(self.right,x)),self.canvasy(5),max(self.left,min(self.right,e.x)),self.canvasy(self.winfo_height()-10),outline='#1468ac',dash=(4,3),tags='selection_box');return
        shift=(x-e.x)/max(1,self.right-self.left)*(hi-lo)
        self.set_range(lo+shift,hi+shift); self.redraw()
    def release(self,e):
        start=self.drag_start;self.drag_start=None
        if start and self.moved and self.box_zoom:
            a,b=sorted((self.time_at(start[0]),self.time_at(e.x)));self.set_range(a,b);self.redraw()
        elif not self.moved:self.pinned=not self.pinned;self.hover(e,True)
    def set_range(self,lo,hi):
        full=self.series.timeline
        if not full: return
        span=min(max(1,hi-lo),max(1,full[-1]-full[0]))
        lo=max(full[0],min(lo,full[-1]-span)); self.view=(lo,lo+span)
    def zoom(self,e):
        if not self.series.timeline: return
        lo,hi=self.bounds(); center=self.time_at(e.x); ratio=(center-lo)/max(1,hi-lo)
        span=(hi-lo)*(.65 if e.delta>0 else 1.5)
        self.set_range(center-span*ratio,center+span*(1-ratio)); self.pinned=False; self.redraw()
    def open_packet(self,e):
        if self.coords and self.on_packet:
            point=min(self.coords,key=lambda p:(p[0]-e.x)**2+(p[1]-self.canvasy(e.y))**2)
            if (point[0]-e.x)**2+(point[1]-self.canvasy(e.y))**2<=144:self.on_packet(point[2])
