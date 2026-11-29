import json
import zlib
import pyarrow as pa
import pyarrow.parquet as pq
import core,trends
from protocol_editor import save_protocol,Editor
from test_core import packet

def test_multifile_reopen_cache_and_protocol_change(tmp_path):
    sources=[]
    for i in range(2):
        path=tmp_path/f'{i}.parquet'; pq.write_table(pa.table({'data':[packet(bytes([i+1,0]))]*3}),path); sources.append(path)
    p=core.default_protocol(); p['messages']=[{'frequency':50,'signals':[{'id':'s','name':'test','type':'u8','byte_offset':0}]}]
    target=tmp_path/'a.railview'; core.import_files(sources,'data',p,target)
    db=core.open_db(target)
    assert db.execute('SELECT count(DISTINCT source),count(*) FROM packets').fetchone()[:]==(2,6)
    first,stats=trends.collect(db,['s'],'1=1',[]); assert stats['cache_misses']==6
    db.close(); db=core.open_db(target)
    second,stats=trends.collect(db,['s'],'1=1',[]); assert stats['cache_hits']==6 and first==second
    assert [x[1] for x in next(iter(second.values()))]==[1,1,1,2,2,2]
    db.close()
    p['messages'][0]['signals'][0]['scale']=10
    save_protocol(p,tmp_path/'edited.json'); loaded=core.load_protocol(tmp_path/'edited.json')
    other=tmp_path/'b.railview'; core.import_files(sources,'data',loaded,other); db=core.open_db(other)
    third,stats=trends.collect(db,['s'],'1=1',[])
    assert stats['cache_hits']==0 and next(iter(third.values()))[0][1]==10
    db.close()

def test_editor_applies_and_validates(monkeypatch):
    import tkinter as tk
    root=tk.Tk(); p=core.default_protocol(); p['messages']=[{'frequency':50,'signals':[{'id':'s','name':'old','type':'u8','byte_offset':0}]}]
    editor=Editor(root,p,lambda path:None); editor.tree.selection_set('0'); editor.select()
    editor.vars['name'].set('new'); editor.vars['remark'].set('备注'); editor.apply()
    assert editor.p['messages'][0]['signals'][0]['remark']=='备注'
    assert editor.p['messages'][0]['signals'][0]['name']=='new'
    assert p['messages'][0]['signals'][0]['name']=='old'
    errors=[]
    import protocol_editor
    monkeypatch.setattr(protocol_editor.messagebox,'showerror',lambda title,text,**kw:errors.append(text))
    editor.add()
    assert editor.draft and not editor.vars['name'].get()
    assert len(editor.p['messages'][0]['signals'])==1
    editor.vars['name'].set('draft')
    editor.add()
    assert editor.vars['name'].get()=='draft'
    editor.cancel_edit()
    assert not editor.draft and len(editor.p['messages'][0]['signals'])==1
    editor.add()
    editor.vars['name'].set('added signal')
    editor.apply()
    assert len(editor.p['messages'][0]['signals'])==2
    assert 'id' not in editor.vars and len(editor.p['messages'][0]['signals'][1]['id'])==32
    assert editor.p['messages'][0]['signals'][0]['id']=='s'
    editor.add()
    editor.vars['name'].set('new')
    editor.apply()
    assert len(editor.p['messages'][0]['signals'])==2 and '重复' in errors[-1]
    editor.cancel_edit()
    editor.tree.selection_set('0')
    editor.select()
    editor.vars['name'].set('not applied')
    editor.cancel_edit()
    assert editor.vars['name'].get()=='new'
    core.validate_protocol(editor.p); editor.destroy(); root.destroy()


def test_protocol_editor_layout_and_deletions(monkeypatch, tmp_path):
    from tkinter import ttk, simpledialog
    import app
    import protocol_editor

    monkeypatch.setattr(app, 'BASE', tmp_path)
    root = app.App()
    p = core.default_protocol()
    p['version'] = ''
    p['messages'] = [dict(protocol_id='19', frequency=50, package_order=1,
                          signals=[dict(id='a', name='信号A', name_en='signal_a', unit='km/h',
                                        type='u8', byte_offset=0)])]
    p['vehicle_mapping'] = {'47': {'protocol_id': '19', 'vehicle_code': '47'}}
    saved = []
    editor = Editor(root, p, None, on_commit=lambda data: saved.append(data.copy()))
    try:
        root.update()
        def walk(parent):
            for child in parent.winfo_children():
                yield child
                yield from walk(child)

        widgets = list(walk(editor))
        buttons = {w.cget('text'): w for w in widgets if isinstance(w, ttk.Button)}
        assert '车辆映射' not in buttons and '保存版本' not in buttons
        menus = {w.cget('text'):w for w in widgets if isinstance(w, ttk.Menubutton)}
        assert '导入' not in menus and '协议' in menus
        assert buttons['导入'].winfo_x() < buttons['导出'].winfo_x() < buttons['保存'].winfo_x()
        assert not any(isinstance(widget, ttk.Label) and widget.cget('text') == '操作组' for widget in widgets)
        assert editor.group_commands.entrycget(0, 'label') == '选择协议'

        search_row = buttons['搜索'].master
        entries = [widget for widget in search_row.winfo_children() if isinstance(widget, ttk.Entry)]
        assert [str(entry.cget('textvariable')) for entry in entries] == [
            str(editor.filters.minimum), str(editor.filters.maximum), str(editor.search)]
        assert '筛选' not in buttons and buttons['清空条件'].master == search_row
        assert buttons['搜索'].pack_info()['side'] == buttons['清空条件'].pack_info()['side'] == 'right'
        assert editor.tree.item('0', 'values')[:4] == ('19', '1', '信号A', 'signal_a')
        assert [editor.tree.heading(col, 'text') for col in editor.tree['columns'][:4]] == [
            '协议 ID', '包序号', '中文名', '英文名']
        labels = [widget.cget('text') for widget in widgets if isinstance(widget, ttk.Label)]
        assert '版本' in labels and '版本（必填）' not in labels
        assert '单位' not in labels and '位数' not in labels
        assert {'协议组名称', '解析倍率', '解析偏移'} <= set(labels)
        assert not editor.grid_slaves(row=7)
        form = editor.entries['name'].master
        assert [form.grid_slaves(row=0, column=column)[0]['text'] for column in range(3)] == [
            '中文名', '英文名', '包序号']
        editor.search.set(' 信号a ')
        editor.filters.minimum.set('1')
        buttons['搜索'].invoke()
        assert not editor.tree.get_children()
        editor.filters.minimum.set('0')
        editor.filters.keyword_entry.focus_force()
        root.update()
        editor.filters.keyword_entry.event_generate('<Return>')
        assert len(editor.tree.get_children()) == 1
        editor.search.set('其他关键词')
        buttons['搜索'].invoke()
        assert not editor.tree.get_children()
        buttons['清空条件'].invoke()
        assert editor.search.get() == editor.filters.minimum.get() == ''
        assert len(editor.tree.get_children()) == 1
        assert buttons['应用'].master.grid_info()['row'] == 6
        assert buttons['取消'].master == buttons['应用'].master
        assert menus['协议'].master == buttons['新增信号'].master == buttons['删除信号'].master
        for w in widgets:
            if isinstance(w, (ttk.Button, ttk.Entry)) and w.winfo_ismapped():
                assert w.winfo_rootx()+w.winfo_width() <= editor.winfo_rootx()+editor.winfo_width(), w
                assert w.winfo_rooty()+w.winfo_height() <= editor.winfo_rooty()+editor.winfo_height(), w

        editor.commit()
        assert editor.note.get() == '请填写版本。' and not saved
        editor.version.set('v1')
        editor.tree.selection_set('0')
        editor.select()
        assert editor.vars['package_order'].get() == '1'
        editor.vars['package_order'].set('7')
        editor.vars['remark'].set('更新后的备注')
        monkeypatch.setattr(protocol_editor.messagebox, 'askyesno', lambda *_args, **_kwargs: False)
        assert editor.apply() is False and editor.p['messages'][0]['package_order'] == 1
        monkeypatch.setattr(protocol_editor.messagebox, 'askyesno', lambda *_args, **_kwargs: True)
        assert editor.apply() is True and editor.p['messages'][0]['package_order'] == 7
        assert editor.tree.set('0', 'remark') == '更新后的备注'
        assert editor.p['messages'][0]['signals'][0]['unit'] == 'km/h'

        endian = editor.entries['endian']
        length = editor.entries['length']
        assert endian.instate(['disabled']) and length.instate(['disabled'])
        assert tuple(endian['values']) == ('大端', '小端')

        def choose_type(value):
            editor.entries['type'].set(value)
            editor.entries['type'].event_generate('<<ComboboxSelected>>')

        for typ, count in [('u16', '2'), ('u32', '4'), ('u64', '8')]:
            choose_type(typ)
            assert endian.instate(['readonly', '!disabled'])
            assert length.instate(['readonly', '!disabled']) and length.get() == count
        choose_type('u16')
        endian.current(1)
        assert editor.apply()
        signal = editor.p['messages'][0]['signals'][0]
        assert signal['endian'] == 'little' and core.decode_field(bytes([1, 2]), signal)['raw'] == 513

        choose_type('ascii')
        assert endian.instate(['disabled']) and length.instate(['!disabled', '!readonly'])
        length.insert(0, '3')
        choose_type('bytes')
        assert length.get() == '3' and editor.apply()
        assert signal['length'] == 3 and signal['type'] == 'bytes'
        choose_type('bits_msb')
        assert length.instate(['disabled']) and 'bit_length' not in editor.entries
        monkeypatch.setattr(simpledialog, 'askinteger', lambda *_args, **_kwargs: 5)
        assert editor.apply() and signal['bit_length'] == 5
        editor.vars['remark'].set('保留位段宽度')
        assert editor.apply() and signal['bit_length'] == 5
        assert '解析脚本' not in editor.note.get()

        monkeypatch.setattr(protocol_editor.messagebox, 'askyesno', lambda *_args, **_kwargs: False)
        buttons['删除信号'].invoke()
        assert editor.p['messages'][0]['signals']
        monkeypatch.setattr(protocol_editor.messagebox, 'askyesno', lambda *_args, **_kwargs: True)
        buttons['删除信号'].invoke()
        assert not editor.p['messages'][0]['signals']

        monkeypatch.setattr(simpledialog, 'askstring', lambda *_args, **_kwargs: '19')
        values = iter((50, 2))
        monkeypatch.setattr(simpledialog, 'askinteger', lambda *_args, **_kwargs: next(values))
        editor.group_commands.invoke('新增协议')
        assert editor.target_group['package_order'] == 2
        buttons['新增信号'].invoke()
        editor.vars['name'].set('新信号')
        buttons['应用'].invoke()
        assert editor.p['messages'][1]['signals'][0]['name'] == '新信号'

        selection = []
        def select_group(index, command='选择协议'):
            def confirm():
                dialog = next(widget for widget in editor.winfo_children() if isinstance(widget, simpledialog.Dialog))
                selection.append(dialog.box.current())
                if index is None:
                    dialog.cancel()
                else:
                    dialog.box.current(index)
                    dialog.ok()
            root.after(50, confirm)
            editor.group_commands.invoke(command)

        select_group(0)
        assert editor.target_group['package_order'] == 7 and not editor.target_group['signals']
        select_group(None, '删除协议')
        assert selection[-1] == 0 and len(editor.p['messages']) == 2
        editor.preferred_group = None
        select_group(None, '删除协议')
        assert selection[-1] == 1 and len(editor.p['messages']) == 2
        deletion = []
        monkeypatch.setattr(protocol_editor.messagebox, 'askyesno',
                            lambda _title, message, **_kwargs: deletion.append(message) or True)
        select_group(1, '删除协议')
        assert selection[-1] == 1 and '包 2' in deletion[0] and '1 条信号' in deletion[0]
        assert [group['package_order'] for group in editor.p['messages']] == [7]
        buttons['保存'].invoke()
        assert saved[0]['vehicle_mapping'] == p['vehicle_mapping']
    finally:
        root.close_app()



def test_protocol_editor_preserves_pending_signal_when_filtering_and_switching(tmp_path, monkeypatch):
    import app
    import protocol_editor

    monkeypatch.setattr(app, 'BASE', tmp_path)
    root = app.App()
    p = core.default_protocol()
    p['messages'] = [dict(frequency=50, signals=[
        dict(id='a', name='First', type='u8', byte_offset=0),
        dict(id='b', name='Second', type='u8', byte_offset=1)])]
    editor = Editor(root, p, None)
    try:
        editor.tree.selection_set('0')
        editor.select()
        editor.vars['name'].set('Updated')
        editor.search.set('Second')
        editor.search_signals()
        assert editor.vars['name'].get() == 'Updated' and editor.has_pending_signal()
        editor.tree.selection_set('0')
        monkeypatch.setattr(protocol_editor.tk_messagebox, 'askyesnocancel', lambda *_a, **_kw: None)
        editor.select()
        assert editor.vars['name'].get() == 'Updated'

        editor.tree.selection_set('0')
        monkeypatch.setattr(protocol_editor.tk_messagebox, 'askyesnocancel', lambda *_a, **_kw: True)
        editor.select()
        assert editor.vars['name'].get() == 'Second'
        assert editor.p['messages'][0]['signals'][0]['name'] == 'Updated'
        editor.add()
        editor.vars['name'].set('Unsaved draft')
        editor.search.set('')
        editor.search_signals()
        assert editor.draft and editor.vars['name'].get() == 'Unsaved draft'
        editor.tree.selection_set('0')
        monkeypatch.setattr(protocol_editor.tk_messagebox, 'askyesnocancel', lambda *_a, **_kw: False)
        editor.select()
        assert not editor.draft and len(editor.p['messages'][0]['signals']) == 2
    finally:
        root.close_app()
