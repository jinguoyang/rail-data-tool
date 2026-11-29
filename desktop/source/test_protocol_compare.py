import copy
import pytest
import protocol_compare as pc
from test_presets import protocol


def test_compare_fields_and_identity():
    old=protocol();new=copy.deepcopy(old)
    new['messages'][0]['signals'][0]['byte_offset']=4
    new['messages'][0]['signals'][0]['remark']='changed'
    new['messages'][0]['signals'].pop();new['messages'][0]['signals'].append({'id':'s3','name':'new','type':'u8','byte_offset':1})
    r=pc.compare(old,new,('1',50),('1',50));assert [x[1] for x in r]==['修改','删除','新增']
    assert r[0][2]['byte_offset']==0 and r[0][3]['byte_offset']==4
    new['messages'][0]['package_order']=2
    r=pc.compare(old,new,('1',50),('1',50));assert all(x[1]!='修改' for x in r) and len(r)==4
    new['messages'][0]['signals'].append(copy.deepcopy(new['messages'][0]['signals'][0]))
    with pytest.raises(ValueError,match='重复'):pc.compare(old,new,('1',50),('1',50))


def test_comparison_ui(tmp_path,monkeypatch):
    import app
    monkeypatch.setattr(app,'BASE',tmp_path);a=app.App();p=protocol();q=copy.deepcopy(p);q['messages'][0]['signals'][0]['type']='u16'
    try:
        a.show_protocol_comparison(p,q,('1',50),('1',50),'old','new',a);a.update()
        win=next(w for w in a.winfo_children() if isinstance(w,app.tk.Toplevel));trees=[]
        def find(w):
            if isinstance(w,app.ttk.Treeview):trees.append(w)
            for c in w.winfo_children():find(c)
        find(win);assert len(trees)==1 and len(trees[0].get_children())==1
        trees[0].selection_set(trees[0].get_children()[0]);a.update();win.destroy()
    finally:a.close_app()


def test_version_picker_explicit_direction(tmp_path,monkeypatch):
    import json,app
    lib=tmp_path/'protocols';lib.mkdir();p=protocol();q=copy.deepcopy(p);q['version']='v2';q['messages'][0]['signals'][0]['byte_offset']=4
    (lib/'a.json').write_text(json.dumps(p),encoding='utf8');(lib/'b.json').write_text(json.dumps(q),encoding='utf8')
    monkeypatch.setattr(app,'BASE',tmp_path);a=app.App()
    try:
        import time
        a.windows.protocols()
        win=a.windows.open_windows['协议编辑器']
        deadline=time.monotonic()+10
        while win.running and time.monotonic()<deadline:
            a.update()
            time.sleep(.02)
        assert not win.running
        def descendants(w):
            for c in w.winfo_children():
                yield c
                yield from descendants(c)
        box=next(w for w in descendants(win) if isinstance(w,app.ttk.Treeview))
        ids=box.get_children()
        assert len(ids)==2 and {box.set(row, 'version') for row in ids} == {'v1', 'v2'}
        box.selection_set(ids[0])
        next(w for w in descendants(win) if isinstance(w,app.ttk.Button) and w.cget('text')=='协议组对比').invoke();a.update()
        dialog=next(w for w in win.winfo_children() if isinstance(w,app.tk.Toplevel));dialog.update();combos=[w for w in descendants(dialog) if isinstance(w,app.ttk.Combobox)];assert len(combos)==2
        for index,combo in enumerate(combos):
            rows=[str(item) for item in combo['values']]
            combo.current(next(i for i,item in enumerate(rows) if ('v2' in item)==(index==0)))
        next(w for w in descendants(dialog) if isinstance(w,app.ttk.Button) and w.cget('text')=='开始对比').invoke();a.update()
        result=next(w for w in dialog.winfo_children() if isinstance(w,app.tk.Toplevel));label=next(w for w in descendants(result) if isinstance(w,app.ttk.Label) and str(w.cget('text')).startswith('旧：'))
        assert 'v2' in str(label.cget('text')).splitlines()[0]
    finally:a.close_app()
