import copy
import json
import struct
from pathlib import Path
import tkinter as tk
import pytest
from header_rules import RuleModel,canonical,validate_rule,parse_sample,fingerprint,simplify_rule
from workspace import Workspace

PRESETS=json.loads((Path(__file__).parents[1]/'header-presets.json').read_text('utf8'))


def sample(rule):
    raw=bytearray(validate_rule(rule))
    marker=bytes.fromhex(rule.get('marker',''));raw[:len(marker)]=marker
    for key in ('vehicle','time','millis','type','order'):
        field=rule.get(key)
        if field is None or field['encoding']=='constant':continue
        offset=field.get('offset',0);encoding=field['encoding']
        if key=='time' and rule.get('timeKind')=='calendar':
            raw[offset:offset+6]=bytes((26,11,12,8,0,0));continue
        if encoding in ('ascii','asciiMap'):
            text='042' if encoding=='ascii' else next(iter(field['mapping']))
            raw[offset:offset+field['length']]=text.encode().ljust(field['length'],b' ')
        elif encoding in ('decimalPair','split100'):
            raw[offset:offset+2]=bytes((1,23))
        elif encoding=='u8x100': raw[offset]=4
        else:
            from header_rules import ENCODINGS
            number=1794441600 if key=='time' else 123 if key=='millis' else 21 if key=='vehicle' else 2
            raw[offset:offset+ENCODINGS[encoding]]=number.to_bytes(ENCODINGS[encoding],'little' if encoding.endswith('le') else 'big',signed=encoding.startswith('i'))
    return bytes(raw)


@pytest.mark.parametrize('key',list(PRESETS))
def test_all_existing_presets_round_trip_losslessly(key):
    rule=PRESETS[key]['rule']
    model=RuleModel(rule)
    assert model.export(rows=model.rows())==rule
    assert parse_sample(model.export(rows=model.rows()),sample(rule))==parse_sample(rule,sample(rule))


def test_structure_identity_ignores_defaults_and_hex_spacing():
    rule=copy.deepcopy(PRESETS['shenzhen12']['rule'])
    other=copy.deepcopy(rule)
    other['marker']='aaabac';other['adjustmentSeconds']=0;other['minimumVehicleLength']=1
    assert fingerprint(rule)==fingerprint(other)


def test_auto_id_reuse_and_structure_changes_preserve_protocol_references(tmp_path):
    workspace=Workspace(tmp_path)
    rule=PRESETS['shenzhen12']['rule']
    header=dict(name='header',format='sz12',rule=rule)
    key,created=workspace.store_header_definition(header)
    assert created and len(key)==32
    same,new=workspace.store_header_definition(dict(header,name='another name'))
    assert same==key and not new
    workspace.put('protocol_index','protocol',dict(header=key))
    updated=copy.deepcopy(header);updated['name']='changed header';updated['rule']['vehicle']['offset']=13
    replacement,created=workspace.store_header_definition(updated,key)
    assert created and replacement!=key
    assert workspace.get('header',key)['rule']['vehicle']['offset']==12
    assert workspace.get('protocol_index','protocol')['header']==key
    assert len(workspace.get('header',replacement)['version'])==64


def test_form_all_presets_and_explicit_advanced_json(tmp_path):
    from header_form import HeaderRuleForm
    root=tk.Tk()
    try:
        form=HeaderRuleForm(root,PRESETS['shenzhen12']['rule'])
        form.pack(fill='both',expand=True)
        for key,item in PRESETS.items():
            form.set_rule(item['rule'])
            assert form.get_rule()==simplify_rule(item['rule']),key
            assert form.tabs.index(form.tabs.select())==0
        form.set_rule(PRESETS['wuxi']['rule'])
        assert form.mappings['type']=={'01':1,'02':2}
        form.set_rule(PRESETS['hangzhou4']['rule'])
        assert form.get_rule()['millis'] is None
        form.json.insert('end',' ')
        form.json.edit_modified(True)
        with pytest.raises(ValueError,match='尚未应用'):form.get_rule()
        form.apply_json()
        assert form.get_rule()==simplify_rule(PRESETS['hangzhou4']['rule'])
        form.set_rule(PRESETS['shenzhen6']['rule'])
        assert form.rows['order'][1]['offset'].instate(['disabled'])
        assert form.rows['order'][1]['value'].instate(['!disabled'])
        path=Path(__file__).parents[1]/'build'/'header-form-validation.json'
        path.parent.mkdir(exist_ok=True)
        fixture=[]
        for key,item in PRESETS.items():
            form.set_rule(item['rule']);rule=form.get_rule();raw=sample(rule)
            expected=parse_sample(rule,raw)
            fixture.append(dict(id=key,rule=rule,raw=raw.hex(),expected=expected))
        path.write_text(json.dumps(fixture,ensure_ascii=False),encoding='utf8')
    finally:root.destroy()


def test_invalid_fields_and_sample_are_rejected():
    rule=copy.deepcopy(PRESETS['shenzhen12']['rule'])
    with pytest.raises(ValueError,match='长度不足'):parse_sample(rule,b'')
    rule['vehicle']['offset']=-1
    with pytest.raises(ValueError,match='偏移'):validate_rule(rule)


def test_explicit_packet_layout_decodes_signals_and_preserves_old_parser(tmp_path):
    import core
    from test_core import packet
    raw=packet(b'\x07')
    rule=PRESETS['shenzhen12']['rule']
    layout=dict(payloadStart=28,tailLength=5,tailMarker='BA BB BC',length=dict(offset=26,encoding='u16be'),lengthKind='payload',project=dict(offset=6,length=6,encoding='ascii'))
    protocol=dict(format='custom',timezone='+08:00',headerDefinitions=[dict(id='head',rule=rule,layout=layout)],messages=[dict(frequency=50,signals=[dict(id='value',name='value',type='u8',byte_offset=0)])])
    core.validate_protocol(protocol)
    h,values,status,error=core.decode_packet(raw,protocol)
    assert values['value']['value']==7 and h['payload_start']==28
    assert h['epoch_ms']==core.parse_header(raw,'sz12')['epoch_ms']
    assert h['train']==core.parse_header(raw,'sz12')['train']
    assert list(core.split_protocol_packets(raw+raw,protocol))==[(0,raw,''),(len(raw),raw,'')]
    values,errors=core.Decoder(protocol).decode(raw,['value'])
    assert values['value']['value']==7 and not errors
    duplicate=copy.deepcopy(protocol)
    duplicate['headerDefinitions'].append(dict(id='ambiguous',rule=rule,layout=layout))
    with pytest.raises(ValueError,match='多个协议头'):core.parse_protocol_header(raw,duplicate)
    damaged=raw[:-3]+b'BAD'
    assert '未匹配' in list(core.split_protocol_packets(damaged,protocol))[0][2]


def test_packet_structure_is_part_of_identity_and_frozen_in_protocol(tmp_path):
    import core
    workspace=Workspace(tmp_path)
    workspace.put('line','line',dict(name='line'))
    header=dict(name='custom',format='',rule=PRESETS['shenzhen12']['rule'],layout=dict(payloadStart=28,tailLength=5,tailMarker='BABBBC'))
    key,_=workspace.store_header_definition(header)
    changed=copy.deepcopy(header);changed['name']='changed layout';changed['layout']['payloadStart']=30
    other,_=workspace.store_header_definition(changed,key)
    assert other!=key
    protocol=dict(format='custom',name='p',version='1',messages=[])
    saved=workspace.save_protocol(protocol,'line',key)
    assert workspace.get('protocol',saved)['protocol']['headerDefinitions'][0]['layout']['payloadStart']==28


def test_mixed_protocol_versions_are_selected_by_group_and_ambiguity_is_visible(tmp_path):
    import core
    from protocol_collection import build,prefix
    from test_core import packet
    import pyarrow as pa
    import pyarrow.parquet as pq
    first=core.default_protocol();first.update(name='first',version='1',messages=[dict(frequency=50,signals=[dict(id='v',type='u8',byte_offset=0)])])
    second=copy.deepcopy(first);second.update(name='second',version='2');second['messages'][0]['frequency']=100
    entries=[dict(key='first',protocol=first),dict(key='second',protocol=second)]
    collection=build(entries);core.validate_protocol(collection)
    a=packet(b'\x03');b=bytearray(packet(b'\x07'));b[3:6]=(100).to_bytes(3,'big');b=bytes(b)
    parts=list(core.split_protocol_packets(a+b,collection))
    assert [(offset,error) for offset,raw,error in parts]==[(0,''),(len(a),'')]
    decoder=core.Decoder(collection)
    ids=[prefix(entry)+'v' for entry in entries]
    assert decoder.decode(a,ids)[0][ids[0]]['value']==3
    assert ids[1] not in decoder.decode(a,ids)[0]
    assert decoder.decode(b,ids)[0][ids[1]]['value']==7
    file=tmp_path/'mixed.parquet';pq.write_table(pa.table({'data':[a+b]}),file)
    output=tmp_path/'mixed.railview';core.import_files([file],'data',collection,output)
    db=core.open_db(output)
    assert db.execute('select count(*) from packets').fetchone()[0]==2
    db.close()
    same=copy.deepcopy(first);same['version']='2'
    ambiguous=build([dict(key='a',protocol=first),dict(key='b',protocol=same)])
    assert '多个协议或版本' in list(core.split_protocol_packets(a,ambiguous))[0][2]


def test_sync_compares_header_structure_without_user_versions():
    from desktop_windows import sync_status
    rule=PRESETS['shenzhen12']['rule']
    assert sync_status('internal',dict(rule=rule,version='internal-fingerprint'),dict(id='legacy',version='1.0.0',content=rule))=='已同步'


def test_legacy_shenzhen_six_branch_header_can_be_renamed(tmp_path, monkeypatch):
    from tkinter import ttk
    import app
    import core
    import desktop_windows as ui
    from header_form import HeaderRuleForm
    from test_core import packet
    from test_navigation import descendants

    (tmp_path / 'header-presets.json').write_text(json.dumps(PRESETS), encoding='utf-8')
    monkeypatch.setattr(app, 'BASE', tmp_path)
    root = app.App()
    try:
        workspace = root.workspace
        workspace.import_headers()
        protocol = core.load_protocol(Path(__file__).parents[1] / 'protocols' / '深圳6号线支线.json')
        protocol_key = workspace.import_legacy_protocol(protocol)
        before = workspace.get('protocol', protocol_key)
        original = workspace.get('header', 'sz6b')
        assert before['header'] == 'sz6b' and original == {'name': 'sz6b', 'format': 'sz6b'}
        win = ui.Window(root, 'header editor', '1050x680')
        frame = ttk.Frame(win)
        frame.pack(fill='both', expand=True)
        root.windows.header_form(win, frame)
        widgets = list(descendants(frame))
        tree = next(w for w in widgets if isinstance(w, ttk.Treeview))
        editor = next(w for w in widgets if isinstance(w, HeaderRuleForm))
        tree.selection_set('sz6b')
        root.update()
        assert not editor.winfo_ismapped()
        entries = {}
        for label in ('协议头名称', '说明'):
            widget = next(w for w in widgets if isinstance(w, ttk.Label) and w['text'] == label)
            entries[label] = widget.master.grid_slaves(row=widget.grid_info()['row'], column=1)[0]
        name = entries['协议头名称']
        save = next(w for w in widgets if isinstance(w, ttk.Button) and w['text'] == '保存')
        errors = []
        monkeypatch.setattr(ui.messagebox, 'showerror', lambda _title, message, **_kwargs: errors.append(message))
        assert save.instate(['disabled'])
        name.delete(0, 'end')
        name.insert(0, workspace.get('header', 'shenzhen12')['name'])
        save.invoke()
        assert errors and '重复' in errors[-1] and workspace.get('header', 'sz6b') == original
        name.delete(0, 'end')
        name.insert(0, '深圳6号线支线包头')
        entries['说明'].insert(0, '历史分析包头')
        save.invoke()
        root.update()
        header = workspace.get('header', 'sz6b')
        assert header == dict(original, name='深圳6号线支线包头', description='历史分析包头')
        assert tree.selection() == ('sz6b',) and save.instate(['disabled'])
        assert workspace.get('protocol', protocol_key) == before
        raw = packet(bytes([1, 2]))
        assert core.parse_header(raw, header['format']) == core.parse_header(raw, original['format'])
        assert len(errors) == 1
    finally:
        root.close_app()


def test_header_editor_hides_ids_versions_and_keeps_original_definitions(tmp_path,monkeypatch):
    import app
    import desktop_windows as ui
    from header_form import HeaderRuleForm
    from tkinter import ttk
    (tmp_path/'header-presets.json').write_text(json.dumps(PRESETS),encoding='utf8')
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        empty=ui.Window(root,'empty header editor','1280x860')
        empty_frame=ttk.Frame(empty);empty_frame.pack(fill='both',expand=True)
        root.windows.header_form(empty,empty_frame)
        def all_widgets(widget):
            for child in widget.winfo_children():
                yield child
                yield from all_widgets(child)
        label=next(w for w in all_widgets(empty_frame) if isinstance(w,ttk.Label) and w['text']=='协议头名称')
        entry=label.master.grid_slaves(row=label.grid_info()['row'],column=1)[0]
        assert entry.instate(['disabled'])
        next(w for w in all_widgets(empty_frame) if isinstance(w,ttk.Button) and w['text']=='+').invoke()
        assert entry.instate(['!disabled'])
        empty.close()
        root.workspace.import_headers()
        win=ui.Window(root,'header editor','1280x860')
        frame=ttk.Frame(win);frame.pack(fill='both',expand=True)
        root.windows.header_form(win,frame)
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        labels=[w['text'] for w in descendants(frame) if isinstance(w,ttk.Label)]
        assert '协议头标识' not in labels and '下载规则版本' not in labels and '桌面解析格式' not in labels
        editor=next(w for w in descendants(frame) if isinstance(w,HeaderRuleForm))
        tree=next(w for w in descendants(frame) if isinstance(w,ttk.Treeview))
        tree.selection_set('suzhou3');tree.event_generate('<<TreeviewSelect>>');root.update()
        editor.rows['vehicle'][0]['offset'].set('10')
        name_label=next(w for w in descendants(frame) if isinstance(w,ttk.Label) and w['text']=='协议头名称')
        name_entry=name_label.master.grid_slaves(row=name_label.grid_info()['row'],column=1)[0]
        name_entry.delete(0,'end');name_entry.insert(0,'新表单协议头')
        next(w for w in descendants(frame) if isinstance(w,ttk.Button) and w['text']=='保存').invoke()
        root.update()
        assert root.workspace.get('header','suzhou3')['rule']['vehicle']['offset']==9
        key,definition=next((key,item) for key,item in root.workspace.listing('header') if item['name']=='新表单协议头')
        assert len(key)==32 and definition['rule']['vehicle']['offset']==10
        assert definition['format']==''
        buttons={w['text']:w for w in descendants(frame) if isinstance(w,ttk.Button)}
        assert buttons['保存'].instate(['disabled']) and buttons['取消'].instate(['disabled'])
        name_entry.delete(0,'end');name_entry.insert(0,'pending edit')
        assert buttons['保存'].instate(['!disabled'])
        buttons['取消'].invoke()
        assert name_entry.get()=='新表单协议头'
        assert buttons['保存'].instate(['disabled'])
        editor.json.insert('end',' bad');editor.json.edit_modified(True);root.update()
        assert buttons['取消'].instate(['!disabled'])
        buttons['取消'].invoke();root.update()
        assert not editor.json.edit_modified() and buttons['保存'].instate(['disabled'])
        count=len(root.workspace.listing('header'))
        buttons['+'].invoke();root.update()
        draft=tree.selection()[0]
        assert tree.item(draft,'values')==('新建协议头',)
        assert tree.focus()==draft and buttons['保存'].instate(['!disabled'])
        buttons['+'].invoke();assert len(tree.get_children())==count+1
        tree.selection_set('suzhou4');tree.event_generate('<<TreeviewSelect>>');root.update()
        assert not tree.exists(draft) and len(root.workspace.listing('header'))==count
        buttons['+'].invoke();buttons['取消'].invoke();root.update()
        assert tree.selection()==('suzhou4',)
        buttons['+'].invoke();buttons['−'].invoke();root.update()
        assert len(root.workspace.listing('header'))==count
        buttons['+'].invoke();root.update()
        name_entry.delete(0,'end');name_entry.insert(0,'saved draft')
        editor.rows['vehicle'][0]['offset'].set('8')
        buttons['保存'].invoke();root.update()
        saved=tree.selection()[0]
        assert root.workspace.get('header',saved)['name']=='saved draft'
        monkeypatch.setattr(ui.messagebox,'askyesno',lambda *a,**k:True)
        buttons['−'].invoke();root.update()
        assert root.workspace.get('header',saved) is None
        root.workspace.put('protocol_index','reference',dict(header='suzhou3'))
        tree.selection_set('suzhou3');tree.event_generate('<<TreeviewSelect>>');root.update()
        buttons['−'].invoke();root.update()
        assert root.workspace.get('header','suzhou3') is not None
        from header_form import TIME_NAMES
        assert list(TIME_NAMES.values())[-1]=='Unix 毫秒'
        assert '文本字节数' in labels and '位宽（bit）' in labels
        win.close()
    finally:root.close_app()


def test_equivalent_framing_is_deduplicated_and_unknown_advanced_properties_rejected(tmp_path):
    from header_rules import definition_fingerprint
    from packet_layout import validate_layout
    a=dict(rule=PRESETS['shenzhen12']['rule'],layout=dict(payloadStart=28,tailLength=5,tailMarker='BA BB BC'))
    b=copy.deepcopy(a);b['layout'].update(tailMarker='babbBc',lengthAdjustment=0)
    assert definition_fingerprint(a)==definition_fingerprint(b)
    invalid=copy.deepcopy(a['layout']);invalid['unsupported']=True
    with pytest.raises(ValueError,match='不支持'):validate_layout(invalid)


def test_download_type_and_signal_frequency_can_be_configured_separately():
    import core
    from test_core import packet
    rule=copy.deepcopy(PRESETS['shenzhen12']['rule']);rule['type']=dict(encoding='constant',value=7)
    layout=dict(payloadStart=28,tailLength=5,length=dict(offset=26,encoding='u16be'),lengthKind='payload',frequency=dict(offset=3,encoding='u24be'))
    protocol=dict(format='custom',headerDefinitions=[dict(id='head',rule=rule,layout=layout)],messages=[])
    raw=packet(b'1')
    assert parse_sample(rule,raw)['type']==7
    assert core.parse_protocol_header(raw,protocol)['frequency']==50


def test_lengths_are_derived_and_vehicle_minimum_is_ignored():
    rule=copy.deepcopy(PRESETS['hangzhou6']['rule'])
    rule['minimumLength']=1000;rule['minimumVehicleLength']=20
    raw=bytearray(sample(PRESETS['hangzhou6']['rule']))
    raw[9:15]=b'1     '
    assert validate_rule(rule)==23
    assert parse_sample(rule,bytes(raw))['vehicle']=='1'
    normalized=simplify_rule(rule)
    assert normalized['minimumLength']==23 and normalized['minimumVehicleLength']==1


def test_integer_width_and_endian_linked_controls():
    from header_form import HeaderRuleForm,TIME_NAMES,ENCODING_NAMES
    root=tk.Tk()
    try:
        form=HeaderRuleForm(root,PRESETS['suzhous1-guiyang2']['rule'])
        assert set(form.variables)=={'marker','timeKind'}
        assert form.variables['timeKind'].get()==TIME_NAMES['epochSecondsMinus8']
        assert form.get_rule()['adjustmentSeconds']==-28800
        form.variables['timeKind'].set(TIME_NAMES['epochSeconds'])
        assert form.get_rule()['adjustmentSeconds']==0
        variables,widgets=form.rows['vehicle']
        assert variables['encoding'].get()==ENCODING_NAMES['signed']
        assert variables['bits'].get()=='16' and variables['endian'].get()=='大端'
        variables['bits'].set('24');variables['endian'].set('小端');form.update_states()
        assert form.get_rule()['vehicle']['encoding']=='i24le'
        variables['bits'].set('8');form.update_states()
        assert widgets['endian'].instate(['disabled'])
        assert form.get_rule()['vehicle']['encoding']=='i8'
        variables['encoding'].set(ENCODING_NAMES['constant']);form.update_states()
        assert widgets['bits'].instate(['disabled']) and widgets['endian'].instate(['disabled'])
        layout=dict(payloadStart=28,tailLength=5,length=dict(offset=26,encoding='u16le'),lengthKind='payload',frequency=dict(offset=3,encoding='u24be'))
        form.set_layout(layout)
        exported=form.get_layout()
        assert exported['length']['encoding']=='u16le'
        assert form.layout_vars['lengthBits'].get()=='16' and form.layout_vars['lengthEndian'].get()=='小端'
        assert exported['frequency']['encoding']=='u24be'
        form.variables['timeKind'].set(TIME_NAMES['epochMillis']);form.update_states()
        variables['encoding'].set(ENCODING_NAMES['signed'])
        assert form.rows['millis'][1]['encoding'].instate(['disabled'])
        assert form.get_rule()['millis'] is None
    finally:root.destroy()


def test_legacy_agent_constraints_need_explicit_resync_after_simplifying():
    from desktop_windows import sync_status
    from header_rules import requires_new_integer_codec
    rule=copy.deepcopy(PRESETS['hangzhou6']['rule'])
    assert sync_status('head',dict(rule=simplify_rule(rule)),dict(content=rule))!='已同步'
    assert not requires_new_integer_codec(rule)
    rule['vehicle']=dict(encoding='u24le',offset=9)
    assert requires_new_integer_codec(rule)



def test_selection_conflicts_use_header_layout_and_overlapping_vehicle_groups():
    import core
    from protocol_collection import ensure_distinguishable

    first = core.default_protocol()
    first.update(name='线路', version='旧版',
                 messages=[dict(frequency=50, protocol_id='first', package_order=1, signals=[])],
                 vehicle_mapping={'P001': {'protocol_id': 'first'}})
    second = copy.deepcopy(first)
    second.update(format='sz6b', version='新版',
                  vehicle_mapping={'P001': {'protocol_id': 'different'}})
    second['messages'][0]['protocol_id'] = 'different'
    entries = [dict(protocol=first), dict(protocol=second)]

    with pytest.raises(ValueError, match='旧版.*新版.*500 ms'):
        ensure_distinguishable(entries)

    second['vehicle_mapping'] = {'P002': {'protocol_id': 'different'}}
    ensure_distinguishable(entries)
    second['vehicle_mapping'] = {'P001': {'protocol_id': 'different'}}
    group = second['messages'][0]
    for field, value in [('frequency', 100), ('package_order', 2), ('train', '002')]:
        baseline = group.copy()
        group[field] = value
        ensure_distinguishable(entries)
        group.clear()
        group.update(baseline)

    definition = dict(id='old-header', rule=copy.deepcopy(PRESETS['shenzhen12']['rule']),
                      layout=dict(payloadStart=28, tailLength=5, tailMarker='BA BB BC'))
    first.update(format='custom', headerDefinitions=[definition])
    changed = copy.deepcopy(definition)
    changed.update(id='new-header')
    changed['layout']['tailMarker'] = 'babbbc'
    second.update(format='custom', headerDefinitions=[changed])
    with pytest.raises(ValueError, match='相同包头'):
        ensure_distinguishable(entries)
    changed['rule']['marker'] = '01 02 03'
    ensure_distinguishable(entries)
