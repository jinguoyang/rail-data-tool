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


def test_line_catalog_has_no_agent_line_or_directory_mapping(tmp_path,monkeypatch):
    import app
    from tkinter import ttk
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.lines();win=root.windows.open_windows['线路配置']
        tabs=next(w for w in win.winfo_children() if isinstance(w,ttk.Notebook))
        assert [tabs.tab(tab,'text') for tab in tabs.tabs()]==['桌面线路库']
    finally:root.close_app()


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
