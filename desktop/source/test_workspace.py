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
