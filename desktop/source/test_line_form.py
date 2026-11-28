import pytest
from workspace import Workspace


@pytest.mark.parametrize('kind', ['protocol', 'protocol_index', 'download_binding'])
def test_delete_line_protects_references(tmp_path, kind):
    workspace=Workspace(tmp_path)
    workspace.put('line','a',dict(name='A',city='city'))
    workspace.put(kind,'reference',dict(line='a'))
    with pytest.raises(ValueError,match='不能删除'):workspace.delete_line('a')
    assert workspace.get('line','a')
    workspace.delete(kind,'reference')
    workspace.delete_line('a')
    assert workspace.get('line','a') is None


def test_line_form_counts_snapshots_and_manages_drafts(tmp_path,monkeypatch):
    import app
    import desktop_windows as ui
    from tkinter import ttk
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        workspace=root.workspace
        workspace.put('line','a',dict(name='A',city='city'))
        workspace.put('protocol_index','one',dict(line='a',groups=[['id'+str(i),1,[1]] for i in range(5)]))
        win=ui.Window(root,'lines','925x640')
        root.windows.line_form(win)
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        tabs=next(w for w in win.winfo_children() if isinstance(w,ttk.Notebook))
        local=tabs.nametowidget(tabs.tabs()[0])
        widgets=list(descendants(local))
        tree=next(w for w in widgets if isinstance(w,ttk.Treeview))
        buttons={w['text']:w for w in widgets if isinstance(w,ttk.Button)}
        def entry(label):
            target=next(w for w in widgets if isinstance(w,ttk.Label) and w['text']==label)
            return target.master.grid_slaves(row=target.grid_info()['row'],column=1)[0]
        assert not any(isinstance(w,ttk.Label) and '线路标识' in w['text'] for w in widgets)
        assert 'id' not in tree['columns']
        name=entry('线路名称')
        assert tree.item('a','values')[-1]=='1'
        assert buttons['保存线路'].instate(['disabled'])
        buttons['+'].invoke();root.update()
        draft=tree.selection()[0]
        assert tree.item(draft,'values')[0]=='新建线路'
        assert len(workspace.listing('line'))==1
        buttons['+'].invoke();assert len(tree.get_children())==2
        tree.selection_set('a');root.update()
        assert not tree.exists(draft) and len(workspace.listing('line'))==1
        name.delete(0,'end');name.insert(0,'edited');buttons['取消'].invoke()
        assert name.get()=='A' and buttons['保存线路'].instate(['disabled'])
        buttons['+'].invoke();root.update()
        notices=[]
        monkeypatch.setattr(ui.messagebox,'showinfo',lambda title,text,**k:notices.append(text))
        name.insert(0,'Ａ');buttons['保存线路'].invoke()
        assert workspace.get('line','a')['name']=='A'
        assert '重复' in notices[-1] and len(workspace.listing('line'))==1
        name.delete(0,'end');name.insert(0,'unique');buttons['保存线路'].invoke();root.update()
        new=tree.selection()[0]
        assert len(new)==32 and workspace.get('line',new)['name']=='unique'
        name.delete(0,'end');name.insert(0,'A');buttons['保存线路'].invoke()
        assert workspace.get('line',new)['name']=='unique' and '重复' in notices[-1]
        buttons['取消'].invoke()
        assert buttons['保存线路'].instate(['disabled'])
        monkeypatch.setattr(ui.messagebox,'askyesno',lambda *a,**k: True)
        buttons['−'].invoke();root.update()
        assert workspace.get('line',new) is None and tree.selection()==('a',)
        buttons['−'].invoke()
        assert workspace.get('line','a') is not None
        workspace.delete('protocol_index','one');buttons['−'].invoke();root.update()
        assert not tree.get_children() and name.instate(['disabled'])
        buttons['+'].invoke();root.update();buttons['取消'].invoke();root.update()
        assert not tree.get_children() and workspace.listing('line')==[]
        win.close()
    finally:root.destroy()


def test_remote_line_names_preserve_agent_ids(tmp_path,monkeypatch):
    import app
    import desktop_windows as ui
    from tkinter import ttk
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.workspace.put('site','site-id',dict(name='Agent A'))
        root.workspace.save_line('Library line',key='legacy-local-id')
        view=dict(lines=[dict(id='legacy-remote-id',name='Remote line',city='',parser='legacy')],parsers=['legacy'],protocols=[],pendingRestart=False)
        class FakeAgent:
            site={'mode':'http'}
            def api(self,path,data=None,**kwargs):
                if path=='/api/system/config':return view
                if path=='/api/config':return dict(lines=view['lines'])
                raise AssertionError(path)
        monkeypatch.setattr(root.windows,'client',lambda key:FakeAgent())
        monkeypatch.setattr(root.windows,'admin_request',lambda win,agent,run,done:done(run()))
        win=ui.Window(root,'lines','925x640');root.windows.line_form(win)
        def walk(widget):
            for child in widget.winfo_children():yield child;yield from walk(child)
        tabs=next(w for w in win.winfo_children() if isinstance(w,ttk.Notebook))
        remote=tabs.nametowidget(tabs.tabs()[1]);widgets=list(walk(remote))
        buttons={w['text']:w for w in widgets if isinstance(w,ttk.Button)}
        tree=next(w for w in widgets if isinstance(w,ttk.Treeview))
        def entry(label):
            w=next(w for w in widgets if isinstance(w,ttk.Label) and w['text']==label)
            return w.master.grid_slaves(row=w.grid_info()['row'],column=1)[0]
        assert 'id' not in tree['columns']
        buttons['读取Agent线路'].invoke();tree.selection_set('legacy-remote-id');root.update()
        name=entry('线路名称');name.delete(0,'end');name.insert(0,'Renamed')
        buttons['纳入/更新'].invoke()
        assert tree.exists('legacy-remote-id') and tree.item('legacy-remote-id','values')[0]=='Renamed'
        buttons['新增线路'].invoke();name.insert(0,'Renamed');entry('启动配置包头').set('legacy')
        notices=[];monkeypatch.setattr(ui.messagebox,'showinfo',lambda title,text,**kw:notices.append(text))
        buttons['纳入/更新'].invoke();assert len(tree.get_children())==1 and '重复' in notices[-1]
        name.delete(0,'end');name.insert(0,'New remote');buttons['纳入/更新'].invoke()
        generated=next(key for key in tree.get_children() if key!='legacy-remote-id')
        assert len(generated)==32
        buttons['引用桌面线路'].invoke()
        dialog=next(w for w in win.winfo_children() if isinstance(w,ui.tk.Toplevel))
        pick=next(w for w in walk(dialog) if isinstance(w,ttk.Combobox))
        assert tuple(pick['values'])==('Library line',)
        next(w for w in walk(dialog) if isinstance(w,ttk.Button)).invoke()
        buttons['纳入/更新'].invoke();assert tree.exists('legacy-local-id')
        frame=ttk.Frame(win)
        sync=ui.SyncForm(root.windows,win,frame)
        win.run=lambda run,done,*args,**kwargs:done(run())
        sync.reload();assert tuple(sync.lines['values'])==('Remote line',)
        sync.line_name.set('Remote line');sync.lines.event_generate('<<ComboboxSelected>>');root.update()
        assert sync.line.get()=='legacy-remote-id'
        win.close()
    finally:root.destroy()


def test_download_uses_names_but_sends_original_line_id(tmp_path,monkeypatch):
    import app
    import desktop_windows as ui
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.download();win=root.windows.open_windows['数据下载']
        calls=[]
        lines=[dict(id='legacy-id',name='Line A',protocolSha256='hash-a'),dict(id='other-id',name='Line B',protocolSha256='hash-b')]
        class FakeAgent:
            site=dict(mode='http')
            def configuration(self,**kwargs):return dict(version='2.1.20',lines=lines)
            def api(self,path,*args,**kwargs):
                calls.append((path,kwargs))
                if path=='/api/disk':return dict(usable=1024)
                if path.startswith('/api/rules/'):return dict(name='Rule',sha256='hash')
                if path=='/api/tasks':return dict(page=1,pages=1,total=0,items=[])
                raise AssertionError(path)
        monkeypatch.setattr(root.windows,'client',lambda key:FakeAgent())
        root.workspace.put('site','hidden-site-id',dict(name='Agent A',mode='http'))
        win.run=lambda run,done,*a,**kw:done(run())
        win.reload_sites(reconnect=False);win.connect()
        assert tuple(win.site_box['values'])==('Agent A',)
        assert tuple(win.line_box['values'])==('Line A','Line B')
        win.line_box.set('Line B');win.line_box.event_generate('<<ComboboxSelected>>');root.update()
        assert win.line.get()=='other-id'
        assert calls[-1][0]=='/api/rules/other-id'
        win.history['line'].set('Line B');win.refresh_history()
        assert calls[-1][1]['params']['line']=='other-id'
        win.reuse(dict(line='legacy-id',format='raw',start='2026-11-01T00:00:00',end='2026-11-02T00:00:00',hdfsPaths=['/data']))
        assert win.line_name.get()=='Line A' and win.line.get()=='legacy-id'
        assert win.query()['line']=='legacy-id'
        win.close()
    finally:root.destroy()


def test_line_actions_fit_initial_and_small_windows(tmp_path,monkeypatch):
    import app
    from tkinter import ttk
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.lines();win=root.windows.open_windows['线路配置'];root.update()
        assert win.winfo_width()>=1040
        def walk(widget):
            for child in widget.winfo_children():
                yield child
                yield from walk(child)
        tabs=next(w for w in win.winfo_children() if isinstance(w,ttk.Notebook))
        for dimensions in ('1040x640','900x560','900x640','zoomed'):
            if dimensions=='zoomed':win.state('zoomed')
            else:win.state('normal');win.geometry(dimensions)
            root.update()
            for tab in tabs.tabs():
                tabs.select(tab);root.update()
                page=tabs.nametowidget(tab)
                buttons=[w for w in walk(page) if isinstance(w,ttk.Button)]
                assert len(buttons)>=4
                for widget in buttons:
                    assert widget.winfo_ismapped(), (dimensions,widget['text'])
                    assert widget.winfo_height()>=widget.winfo_reqheight(), (dimensions,widget['text'])
                    assert widget.winfo_width()>=widget.winfo_reqwidth(), (dimensions,widget['text'])
                    assert widget.winfo_rootx()>=page.winfo_rootx()
                    assert widget.winfo_rootx()+widget.winfo_width()<=page.winfo_rootx()+page.winfo_width(), (dimensions,widget['text'])
                    assert widget.winfo_rooty()+widget.winfo_height()<=page.winfo_rooty()+page.winfo_height(), (dimensions,widget['text'])
                tree=next(w for w in walk(page) if isinstance(w,ttk.Treeview))
                assert tree.winfo_height()>=100, (dimensions,tree.winfo_height())
        win.close()
    finally:root.close_app()
