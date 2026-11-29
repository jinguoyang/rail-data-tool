import hashlib
from pathlib import Path
import threading
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import core
from test_core import packet
from workspace import Workspace, inspect_inputs


def test_zip_same_filenames_and_cancelled_backup(tmp_path):
    source = tmp_path / 'raw.parquet'
    pq.write_table(pa.table({'data': [packet(b'\x01')]}), source)
    archive = tmp_path / 'result.zip'
    with zipfile.ZipFile(archive,'w') as zip:
        zip.write(source,'early/raw.parquet')
        zip.write(source,'late/raw.parquet')
    stop = threading.Event()
    sources = inspect_inputs([archive], stop)
    workspace = Workspace(tmp_path)
    def interrupt(*_):
        stop.set()
    with pytest.raises(InterruptedError):
        workspace.new_batch(sources,'data',core.default_protocol(),stop,interrupt)
    key,batch = workspace.listing('batch')[0]
    assert batch['state'] == '备份已取消'
    assert source.is_file() and archive.is_file()
    stop.clear()
    result, info = workspace.new_batch(sources,'data',core.default_protocol(),stop,lambda *_:None,key=key)
    assert result.parent.parent == tmp_path/'data'
    paths = [result.parent/item['path'] for item in workspace.get('batch',key)['files']]
    assert paths[0] != paths[1]
    assert all(path.name == source.name and path.read_bytes() == source.read_bytes() for path in paths)
    assert {item['sha256'] for item in workspace.get('batch',key)['files']} == {hashlib.sha256(source.read_bytes()).hexdigest()}
    db = core.open_db(result)
    try:
        assert db.execute('select count(*) from packets').fetchone()[0] == 2
    finally:
        db.close()
    workspace.remove_batch(key)
    assert not result.exists() and not workspace.listing('batch')
    assert archive.is_file() and source.is_file()


def test_original_railview_opens_without_protocol_library(tmp_path):
    source = tmp_path/'raw.parquet'
    pq.write_table(pa.table({'data':[packet(b'\x03')]}),source)
    old = tmp_path/'external.railview'
    core.import_files([source],'data',core.default_protocol(),old)
    before = old.read_bytes()
    from app import App
    app = App()
    try:
        app.load_analysis(old)
        assert Path(app.db_path) == old
    finally:
        app.close_app()
    assert before == old.read_bytes()



def test_matched_zip_preserves_hdfs_origin_for_every_packet_and_csv(tmp_path):
    import csv

    source = tmp_path/'records.parquet'
    raw = packet(b'\x01')
    hdfs_source = 'hdfs://cluster/phm/input.parquet'
    pq.write_table(pa.table({'data':[raw+raw], 'source_file':[hdfs_source], 'source_row':[900]}),source)
    archive = tmp_path/'result.zip'
    with zipfile.ZipFile(archive,'w') as result_zip:
        result_zip.write(source,source.name)
    stop = threading.Event()
    workspace = Workspace(tmp_path)
    result, _ = workspace.new_batch(inspect_inputs([archive],stop),'data',core.default_protocol(),stop,lambda *_:None)
    db = core.open_db(result)
    try:
        rows = db.execute('SELECT row_no, part, byte_offset, hdfs_source, hdfs_row FROM packets ORDER BY id').fetchall()
        assert [tuple(row) for row in rows] == [(1,1,0,hdfs_source,900),(1,2,len(raw),hdfs_source,900)]
        target = tmp_path/'export.csv'
        assert core.export_csv(db,target,'1=1',[]) == 2
        with target.open(encoding='utf-8-sig',newline='') as out:
            exported = list(csv.DictReader(out))
        assert [(row['源行号'],row['HDFS 原始文件'],row['HDFS 原始行号']) for row in exported] == [('1',hdfs_source,'900')]*2
    finally:
        db.close()


def test_zip_chooses_frozen_protocol_after_rule_binding_changes(tmp_path):
    import json
    from types import SimpleNamespace
    from desktop_windows import DesktopWindows

    workspace = Workspace(tmp_path)
    first = dict(core.default_protocol(), version='1')
    second = dict(first, version='2')
    first_key, second_key = '1'*64, '2'*64
    workspace.put('protocol',first_key,dict(line='test',protocol=first))
    workspace.put('protocol',second_key,dict(line='test',protocol=second))
    workspace.put('download_binding','site:test',dict(sha256='a'*64,analysis=second_key))
    archive = tmp_path/'result.zip'
    query = dict(line='test',expectedProtocol='a'*64,analysisProtocol=first_key,analysisProtocolSha256=core.protocol_digest(first))
    with zipfile.ZipFile(archive,'w') as result_zip:
        result_zip.writestr('manifest.json',json.dumps(dict(query=query)))
    files = [dict(archive=archive)]
    window = SimpleNamespace(workspace=workspace)
    assert DesktopWindows.archive_protocol(window,files) == first_key
    workspace.put('protocol',first_key,dict(line='test',protocol=second))
    assert DesktopWindows.archive_protocol(window,files) is None


def test_staged_zip_is_consumed_once_and_rebuilds_keep_lineage(tmp_path, monkeypatch):
    source = tmp_path / 'source.parquet'
    pq.write_table(pa.table({'data': [packet(b'x')]}), source)
    archive = tmp_path / 'files.zip'
    member = 'vehicle/source.parquet'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as out:
        out.write(source, member)
    stop = threading.Event()
    workspace = Workspace(tmp_path)
    files = inspect_inputs([archive], stop, workspace.data)
    staged = files[0]['staged']
    archive.unlink()
    source.unlink()
    parent = None
    for _ in range(3):
        target, _ = workspace.new_batch(files, 'data', core.default_protocol(), stop, lambda *_: None)
        assert not staged.exists()
        key = target.parent.name
        batch = workspace.get('batch', key)
        saved = batch['files'][0]
        assert (saved['original'], saved['archive']) == (member, str(archive))
        assert batch.get('parent_batch') == parent
        if parent:
            workspace.remove_batch(parent)
        if parent is None:
            legacy = dict(batch, files=[dict(saved, original=str(target.parent / saved['path']), archive=None)])
            workspace.put('batch', 'legacy', legacy)
            old_backup = workspace.batch_directory('legacy') / saved['path']
            old_backup.parent.mkdir(parents=True)
            old_backup.write_bytes((target.parent / saved['path']).read_bytes())
            recovered = workspace.rebuild_inputs('legacy')[0]
            assert (recovered['original'], recovered['archive']) == (member, str(archive))
        files = workspace.rebuild_inputs(key)
        parent = key


def test_space_check_accounts_for_analysis_before_creating_batch(tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace
    workspace = Workspace(tmp_path)
    monkeypatch.setattr(shutil, 'disk_usage', lambda _: SimpleNamespace(free=2000))
    with pytest.raises(OSError, match='分析库预计'):
        workspace.new_batch([dict(path='a.parquet', size=100, uncompressed=3000)],
                            'data', core.default_protocol(), threading.Event(), lambda *_: None)
    assert workspace.listing('batch') == []


def test_import_probe_recognizes_binary_column_and_keeps_versions_ambiguous(tmp_path):
    from threading import Event
    from workspace import review_analysis_inputs

    source = tmp_path / 'input.parquet'
    pq.write_table(pa.table({'data': [b'not a packet'], 'payload': [packet()]}), source)
    space = Workspace(tmp_path)
    for key, version in [('first', '1'), ('second', '2')]:
        protocol = core.default_protocol()
        protocol.update(name='线路协议', version=version)
        protocol['messages'] = [{'frequency': 50, 'signals': [{'id': 's', 'type': 'u8', 'byte_offset': 0}]}]
        space.put('protocol', key, {'protocol': protocol})
    columns, scores, preferred = review_analysis_inputs([core.inspect_file(source)], space, Event())
    assert columns == ['data', 'payload']
    assert preferred == 'payload'
    assert scores['data'] == []
    assert [row[0] for row in scores['payload']] == ['first', 'second']


def test_import_probe_leaves_column_unselected_when_one_file_has_no_matches(tmp_path):
    from threading import Event
    from workspace import review_analysis_inputs

    space = Workspace(tmp_path)
    protocol = core.default_protocol()
    protocol['messages'] = [{'frequency': 50, 'signals': [{'id': 's', 'type': 'u8', 'byte_offset': 0}]}]
    space.put('protocol', 'fixture', {'protocol': protocol})
    first, second = tmp_path / 'first.parquet', tmp_path / 'second.parquet'
    pq.write_table(pa.table({'data': [packet()], 'alternate': [b'unknown']}), first)
    pq.write_table(pa.table({'data': [None], 'alternate': [b'other-protocol']},
                            schema=pa.schema([('data', pa.binary()), ('alternate', pa.binary())])), second)
    _, scores, preferred = review_analysis_inputs([core.inspect_file(first), core.inspect_file(second)], space, Event())
    assert scores['data'] and preferred is None
