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
        code=entry('线路标识');name=entry('线路名称')
        assert tree.item('a','values')[-1]=='1'
        assert code.instate(['readonly']) and buttons['保存线路'].instate(['disabled'])
        buttons['+'].invoke();root.update()
        draft=tree.selection()[0]
        assert tree.item(draft,'values')[1]=='新建线路'
        assert len(workspace.listing('line'))==1
        buttons['+'].invoke();assert len(tree.get_children())==2
        tree.selection_set('a');root.update()
        assert not tree.exists(draft) and len(workspace.listing('line'))==1
        name.delete(0,'end');name.insert(0,'edited');buttons['取消'].invoke()
        assert name.get()=='A' and buttons['保存线路'].instate(['disabled'])
        buttons['+'].invoke();root.update()
        code.insert(0,'a');name.insert(0,'duplicate');buttons['保存线路'].invoke()
        assert workspace.get('line','a')['name']=='A'
        assert '已存在' in win.status.get()
        code.delete(0,'end');code.insert(0,'new');buttons['保存线路'].invoke();root.update()
        assert workspace.get('line','new')['name']=='duplicate'
        assert buttons['保存线路'].instate(['disabled'])
        monkeypatch.setattr(ui.messagebox,'askyesno',lambda *a,**k: True)
        buttons['−'].invoke();root.update()
        assert workspace.get('line','new') is None and tree.selection()==('a',)
        buttons['−'].invoke()
        assert workspace.get('line','a') is not None
        workspace.delete('protocol_index','one');buttons['−'].invoke();root.update()
        assert not tree.get_children() and name.instate(['disabled'])
        buttons['+'].invoke();root.update();buttons['取消'].invoke();root.update()
        assert not tree.get_children() and workspace.listing('line')==[]
        win.close()
    finally:root.destroy()
