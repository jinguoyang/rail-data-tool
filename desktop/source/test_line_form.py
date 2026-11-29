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
        root.windows.lines()
        win = root.windows.open_windows['线路配置']
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        widgets=list(descendants(win))
        tree=next(w for w in widgets if isinstance(w,ttk.Treeview))
        buttons={w['text']:w for w in widgets if isinstance(w,ttk.Button)}
        def entry(label):
            target=next(w for w in widgets if isinstance(w,ttk.Label) and w['text']==label)
            return target.master.grid_slaves(row=target.grid_info()['row'],column=1)[0]
        assert not any(isinstance(w, ttk.Label) and ('线路标识' in w['text'] or '快照数' in w['text'])
                       for w in widgets)
        assert 'id' not in tree['columns']
        assert set(buttons) == {'+', '−', '保存线路'}
        assert not hasattr(win, 'status_entry')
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
        name.delete(0,'end');name.insert(0,'edited')
        name.focus_force()
        root.update()
        name.event_generate('<Escape>')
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
        name.focus_force()
        root.update()
        name.event_generate('<Escape>')
        assert buttons['保存线路'].instate(['disabled'])
        monkeypatch.setattr(ui.messagebox,'askyesno',lambda *a,**k: True)
        buttons['−'].invoke();root.update()
        assert workspace.get('line',new) is None and tree.selection()==('a',)
        buttons['−'].invoke()
        assert workspace.get('line','a') is not None
        workspace.delete('protocol_index','one');buttons['−'].invoke();root.update()
        assert not tree.get_children() and name.instate(['disabled'])
        buttons['+'].invoke();root.update();buttons['−'].invoke();root.update()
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
        assert not any(isinstance(widget, ttk.Notebook) for widget in win.winfo_children())
        assert not hasattr(win, 'status_entry')
    finally:root.close_app()


def test_line_actions_fit_initial_and_small_windows(tmp_path,monkeypatch):
    import app
    from tkinter import font, ttk
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        root.windows.lines();win=root.windows.open_windows['线路配置'];root.update()
        assert win.winfo_width()>=1040
        def walk(widget):
            for child in widget.winfo_children():
                yield child
                yield from walk(child)
        for dimensions in ('1040x640','900x560','900x640','zoomed'):
            if dimensions=='zoomed':win.state('zoomed')
            else:win.state('normal');win.geometry(dimensions)
            root.update()
            buttons = {w['text']: w for w in walk(win) if isinstance(w, ttk.Button)}
            assert len(buttons) == 3
            for widget in buttons.values():
                assert widget.winfo_ismapped(), (dimensions,widget['text'])
                assert widget.winfo_height()>=widget.winfo_reqheight(), (dimensions,widget['text'])
                assert widget.winfo_width()>=widget.winfo_reqwidth(), (dimensions,widget['text'])
                assert widget.winfo_rootx()>=win.winfo_rootx()
                assert widget.winfo_rootx()+widget.winfo_width()<=win.winfo_rootx()+win.winfo_width(), (dimensions,widget['text'])
                assert widget.winfo_rooty()+widget.winfo_height()<=win.winfo_rooty()+win.winfo_height(), (dimensions,widget['text'])
            tree=next(w for w in walk(win) if isinstance(w,ttk.Treeview))
            assert tree.winfo_height()>=100, (dimensions,tree.winfo_height())
            add, delete, save = (buttons[label] for label in ('+', '−', '保存线路'))
            assert add.winfo_rootx() < delete.winfo_rootx() < save.winfo_rootx()
            assert add.winfo_rooty() == delete.winfo_rooty() == save.winfo_rooty()
            assert add.winfo_height() == delete.winfo_height() == save.winfo_height()
            assert abs(win.line_symbol_font.cget('size')) > abs(font.nametofont('TkDefaultFont').cget('size'))
            entries = sorted((w for w in walk(win) if isinstance(w, ttk.Entry)), key=lambda w: w.winfo_rootx())
            assert len(entries) == 2 and entries[0].winfo_rooty() == entries[1].winfo_rooty()
            assert entries[0].winfo_rootx() + entries[0].winfo_width() < entries[1].winfo_rootx()
            assert save.winfo_rooty() + save.winfo_height() <= tree.winfo_rooty()
        win.close()
    finally:root.close_app()
