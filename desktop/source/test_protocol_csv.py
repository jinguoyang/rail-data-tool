import csv

import pytest

import core
import protocol_csv
from test_core import packet


COLUMNS = ('id', 'protocol_id', 'name_cn', 'name_en', 'byte_offset', 'bit_offset',
           'data_type', 'frames_type', 'package_order', 'parse_script', 'remark', 'target_id')


def write_csv(path, rows, encoding='utf-8-sig'):
    with path.open('w', encoding=encoding, newline='') as output:
        writer = csv.writer(output)
        writer.writerow(COLUMNS)
        writer.writerows(rows)


def test_csv_import_decodes_single_protocol_and_preserves_scripts(tmp_path):
    path = tmp_path/'signals.csv'
    write_csv(path, [
        ('10', '19', '同名', 'a', 0, 2, 'BOOLEAN1', 50, 1, '', '备注,带逗号', '4'),
        ('11', '19', '同名', 'b', 1, 0, 'UNSIGNED16', 50, 1, 'result = String.valueOf(value * 2);', '', ''),
        ('12', '19', '未知脚本', 'c', 0, 0, 'UNSIGNED8', 50, 1, 'callExternal(value);', '', ''),
    ])
    p = protocol_csv.load(path, core.default_protocol())
    assert p['default_protocol_id'] == '19'
    assert p['unsupported_signal_ids'] == ['12']
    fields = p['messages'][0]['signals']
    assert [field['name'] for field in fields][:2] == ['同名', '同名']
    assert fields[0]['remark'] == '备注,带逗号' and fields[0]['source_metadata']['target_id'] == '4'
    assert fields[2]['unavailable_script'] == 'callExternal(value);'
    raw = packet(bytes([4, 1, 2]))
    values, errors = core.Decoder(p).decode(raw, ['10', '11', '12'])
    assert values['10']['value'] == 1 and values['11']['value'] == 516
    assert len(errors) == 1 and errors[0].startswith('12:')


def test_csv_validation_and_multi_protocol_does_not_guess(tmp_path):
    path = tmp_path/'signals.csv'
    rows = [
        ('10', '19', '速度', 'a', 0, '', 'UNSIGNED8', 2, 5, '', '', ''),
        ('11', '20', '电压', 'b', 1, '', 'UNSIGNED8', 2, 0, '', '', ''),
    ]
    write_csv(path, rows, encoding='gb18030')
    p = protocol_csv.load(path, dict(core.default_protocol(), default_protocol_id='19'))
    assert 'default_protocol_id' not in p
    assert [(m['protocol_id'], m['frequency'], m['package_order']) for m in p['messages']] == [
        ('19', 2, 5), ('20', 2, 0)]
    write_csv(path, [rows[0], rows[0]])
    with pytest.raises(ValueError, match='第 3 行.*ID 重复'):
        protocol_csv.load(path, core.default_protocol())


def test_editor_imports_both_formats_and_saves_version(tmp_path, monkeypatch):
    import app
    import protocol_editor
    from tkinter import ttk
    from header_form import HeaderRuleForm
    from test_header_form import PRESETS
    from test_navigation import descendants

    path = tmp_path/'signals.CSV'
    write_csv(path, [('10', '19', '速度', 'a', 0, 0, 'UNSIGNED8', 50, 1, '', '', '')])
    json_path = tmp_path/'existing.JSON'
    protocol_editor.save_protocol(dict(core.default_protocol(), name='JSON 示例', messages=[]), json_path)
    paths = iter((json_path, path))
    monkeypatch.setattr(app, 'BASE', tmp_path)
    monkeypatch.setattr(protocol_editor.filedialog, 'askopenfilename', lambda **kwargs: str(next(paths)))
    root = app.App()
    try:
        line = root.workspace.save_line('测试线路')
        definition = dict(PRESETS['shenzhen12'], format='sz12', layout={'payloadStart': 20, 'tailLength': 1})
        root.workspace.save_header('header', definition)
        root.windows.edit_protocol(root, line, 'header', core.default_protocol(), lambda: None)
        window = next(widget for widget in root.winfo_children() if isinstance(widget, protocol_editor.Editor))
        window.load()
        assert window.name.get() == 'JSON 示例'
        window.version.set('CSV 测试')
        window.load()
        assert '已导入 1 条信号、1 个协议' in window.note.get()
        window.commit()
        assert not window.winfo_exists()
        key, item = root.workspace.listing('protocol')[0]
        assert item['protocol']['default_protocol_id'] == '19'
        assert item['protocol']['version'] == 'CSV 测试'
        root.windows.edit_protocol(root, line, 'header', item['protocol'], lambda: None, replacing=key)
        window = next(widget for widget in root.winfo_children() if isinstance(widget, protocol_editor.Editor))
        assert root.workspace.get('protocol_index', key)['import_date'] in window.metadata_text.get()
        labels = [widget.cget('text') for widget in descendants(window) if isinstance(widget, ttk.Label)]
        assert definition['name'] in labels and not any('载荷起点' in label for label in labels)
        details = next(widget for widget in descendants(window)
                       if isinstance(widget, ttk.Label) and str(widget.cget('textvariable')) == str(window.metadata_text))
        header_name = next(widget for widget in descendants(window)
                           if isinstance(widget, ttk.Label) and widget.cget('text') == definition['name'])
        row = details.master
        assert header_name.master.master == row
        assert details.grid_info()['column'] == 0 and header_name.master.grid_info()['column'] == 1
        assert row.columnconfigure(0)['weight'] == row.columnconfigure(1)['weight'] == 1
        assert row.columnconfigure(0)['uniform'] == row.columnconfigure(1)['uniform']
        view = next(widget for widget in descendants(window)
                    if isinstance(widget, ttk.Button) and widget.cget('text') == '查看协议头')
        assert view.master == header_name.master and view.pack_info()['side'] == 'right'
        view.invoke()
        viewer = window.header_window
        form = next(widget for widget in descendants(viewer) if isinstance(widget, HeaderRuleForm))
        assert form.read_only and form.layout_vars['payloadStart'].get() == '20'
        assert form.rows['vehicle'][0]['offset'].get() == '12'
        assert form.rows['vehicle'][1]['encoding'].instate(['disabled'])
        offset = form.rows['vehicle'][1]['offset']
        offset.insert(0, '99')
        assert offset.get() == '12'
        form.tabs.select(1)
        assert form.json.cget('state') == 'disabled' and '"payloadStart": 20' in form.json.get('1.0', 'end')
        view.invoke()
        assert window.header_window is viewer
    finally:
        root.close_app()
