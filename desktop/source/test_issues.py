"""Regression coverage for packet summaries and explicit signal issue scanning."""
import os
import sqlite3
import threading
import time
from pathlib import Path
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
import core
import issues
from test_core import packet


def analysis(tmp_path):
    source=tmp_path/'input.parquet'
    pq.write_table(pa.table({'data':[b'bad']+[packet(b'\x01\x02') for _ in range(5)]}),source)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[
        {'id':'bounds','name':'越界信号','type':'u8','byte_offset':9},
        {'id':'other','name':'脚本信号','type':'u8','byte_offset':0,'unavailable_script':'unsupported'}]}]
    target=tmp_path/'analysis.railview';core.import_files([source],'data',p,target)
    db=sqlite3.connect(target)
    for n,status in [(2,'长度待核对'),(3,'协议未匹配'),(4,'车辆未匹配'),(5,'字段异常')]:
        db.execute('UPDATE packets SET status=?,error=? WHERE id=?',(status,'包头声明长度 5，当前记录载荷 20；协议不匹配' if n==3 else '测试原因',n))
    db.commit();db.close();return target


def test_counts_and_scan_categories(tmp_path):
    path=analysis(tmp_path);db=core.open_db(path)
    expected=dict.fromkeys(issues.PACKET_STATUSES,1);expected['长度待核对']=2;expected['全部']=5
    assert issues.packet_counts(db)==expected
    assert sum(issues.packet_counts(db,'train=?',['missing']).values())==0
    db.close()
    result=issues.scan_signals(path,'1=1',[],['bounds','other'],'parsed')
    try:
        assert (result['scanned'],result['packets'],result['bounds'],result['other'])==(3,3,3,3)
        db=issues.open_with_scan(path,result['path'])
        where='EXISTS (SELECT 1 FROM issue_scan.errors e WHERE e.packet_id=packets.id AND e.bounds=1)'
        total,rows=core.page(db,where,[],sort='id',descending=True)
        assert total==3 and [r['id'] for r in rows]==[6,5,2]
        out=tmp_path/'selected.csv';core.export_csv(db,out,where,[],['bounds','other'])
        assert len(out.read_text('utf-8-sig').splitlines())==4
        db.close()
    finally:os.unlink(result['path'])
    raw=issues.scan_signals(path,'1=1',[],['bounds','other'],'raw')
    try:assert (raw['bounds'],raw['other'])==(3,0)
    finally:os.unlink(raw['path'])


def test_all_signal_bounds_scan_does_not_claim_script_check(tmp_path):
    path=analysis(tmp_path)
    result=issues.scan_all_bounds(path,'1=1',[])
    try:
        assert (result['scanned'],result['bounds'],result['other'],result['signals'])==(3,3,0,2)
        assert result['kind']=='all_bounds' and result['unknown']==0
        db=issues.open_with_scan(path,result['path'])
        rows=db.execute('SELECT packet_id,details FROM issue_scan.errors ORDER BY packet_id').fetchall()
        assert [r['packet_id'] for r in rows]==[2,5,6]
        assert all('越界信号 [bounds]' in r['details'] for r in rows)
        db.close()
    finally:os.unlink(result['path'])


def test_cancel_scan_discards_partial_file(tmp_path,monkeypatch):
    path=analysis(tmp_path);original=issues.tempfile.mkstemp
    monkeypatch.setattr(issues.tempfile,'mkstemp',lambda **kwargs:original(dir=tmp_path,**kwargs))
    cancel=threading.Event();cancel.set()
    with pytest.raises(InterruptedError):issues.scan_signals(path,'1=1',[],['bounds'],cancel=cancel)
    assert list(tmp_path.glob('rail-signal-issues-*.sqlite'))==[]


def test_issue_panel_navigation_and_scan_lifecycle(tmp_path):
    from app import App
    path=analysis(tmp_path);a=App();a.load_analysis(path);a.update()
    try:
        assert int(a.issue_table.item('all','values')[1])==5
        assert not a.train.get() and not a.frequency.get() and a.total == 6
        a.train.set('70');a.apply_filter()
        a.issue_scope.set('当前车辆/频率/时间');a.change_issue_scope()
        assert int(a.issue_table.item('all','values')[1])==4
        a.issue_scope.set('全部数据');a.change_issue_scope()
        assert int(a.issue_table.item('all','values')[1])==5
        assert int(a.issue_table.item('长度待核对','values')[1])==2
        a.issue_table.selection_set('长度待核对');a.select_issue();a.update()
        assert set(a.packet_tree.get_children())=={'2','3'}
        a.tabs.select(a.info_tab);a.issue_table.selection_set('报文异常');a.select_issue();a.update()
        assert a.tabs.select()==str(a.packet_tab) and a.total==1 and a.packet_tree.get_children()==('1',)
        a.clear_issue_filter();assert a.total==6
        assert not a.chosen
        a.scan_all_signal_bounds();deadline=time.monotonic()+15
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert not a.busy and a.issue_scan_result['kind']=='all_bounds' and a.issue_scan_result['bounds']==3
        assert a.issue_table.item('other','values')[1]=='未扫描'
        a.issue_table.selection_set('bounds');a.select_issue();a.update();assert a.total==3
        a.show_packet(2);assert '全部信号越界检查' in a.packet_note.get() and '越界信号' in a.packet_note.get()
        a.tabs.select(a.info_tab);a.update()
        x,y,w,h=a.issue_table.bbox('bounds');a.issue_table.event_generate('<ButtonRelease-1>',x=x+4,y=y+h//2);a.update()
        assert a.tabs.select()==str(a.packet_tab) and a.total==3
        old_scan=Path(a.issue_scan_path)
        a.value_mode.set('raw');a.change_value_mode();assert old_scan.exists() and a.issue_category=='bounds' and a.total==3
        a.value_mode.set('parsed');a.change_value_mode();assert old_scan.exists()
        a.chosen=['bounds','other'];a.refresh_chosen();assert old_scan.exists()
        a.scan_issue_signals()
        deadline=time.monotonic()+15
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert not a.busy and not old_scan.exists() and a.issue_scan_result['bounds']==3 and a.issue_scan_result['other']==3
        assert int(a.issue_table.item('bounds','values')[1])==3
        a.issue_table.selection_set('bounds');a.select_issue();a.update()
        assert a.total==3 and set(a.packet_tree.get_children())=={'2','5','6'}
        a.show_packet(2);assert '测试原因' in a.packet_note.get() and '字段越界' in a.packet_note.get()
        a.sort_packets('id');a.sort_packets('id');assert a.packet_tree.get_children()[0]=='6'
        scan_path=Path(a.issue_scan_path);assert scan_path.exists()
        a.value_mode.set('raw');a.change_value_mode()
        assert not scan_path.exists() and a.issue_scan_result is None and a.issue_category is None and a.total==6
    finally:a.close_app()

def test_new_analysis_automatically_scans_all_signal_bounds(tmp_path,monkeypatch):
    import app as module
    monkeypatch.setattr(module,'BASE',tmp_path)
    monkeypatch.setattr(module.messagebox,'showinfo',lambda *args,**kwargs:None)
    existing=analysis(tmp_path);db=core.open_db(existing);protocol=core.metadata(db)['protocol'];db.close()
    source=tmp_path/'input.parquet'
    a=module.App();a.protocol=protocol;a.paths=[str(source)];a.file_info=[core.inspect_file(source)]
    try:
        a.start_import();deadline=time.monotonic()+20
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert not a.busy and Path(a.db_path).parent.parent==tmp_path/'data'
        assert (Path(a.db_path).parent/'source'/'F0001'/source.name).read_bytes()==source.read_bytes()
        assert a.tabs.select()==str(a.info_tab)
        assert a.issue_scope.get()=='全部数据' and a.issue_scan_result['kind']=='all_bounds'
        assert a.issue_scan_result['scanned']==5 and a.issue_scan_result['bounds']==5
        assert int(a.issue_table.item('报文异常','values')[1])==1
    finally:a.close_app()


def test_legacy_unmatched_group_is_not_treated_as_normal(tmp_path):
    src=tmp_path/'other.parquet';raw=bytearray(packet(b'\x01'));raw[5]=20
    pq.write_table(pa.table({'data':[bytes(raw)]}),src)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':'s','type':'u8','byte_offset':0}]}]
    path=tmp_path/'legacy.railview';core.import_files([src],'data',p,path)
    selected=issues.scan_signals(path,'1=1',[],['s'])
    try:assert selected['scanned']==1 and selected['not_applicable']==1 and selected['packets']==0
    finally:os.unlink(selected['path'])
    all_fields=issues.scan_all_bounds(path,'1=1',[])
    try:
        assert all_fields['unmatched']==1 and all_fields['other']==1 and all_fields['bounds']==0
        db=issues.open_with_scan(path,all_fields['path']);r=db.execute('select details from issue_scan.errors').fetchone()
        assert '未匹配协议' in r['details'];db.close()
    finally:os.unlink(all_fields['path'])

def test_corrupt_saved_packet_is_reported_without_exporting_empty(tmp_path,monkeypatch):
    from app import App,messagebox
    path=analysis(tmp_path);db=sqlite3.connect(path);db.execute('UPDATE packets SET raw=? WHERE id=6',(b'not-zlib',));db.commit();db.close()
    result=issues.scan_all_bounds(path,'1=1',[])
    assert result['other']==1 and result['bounds']==2
    os.unlink(result['path'])
    a=App();a.load_analysis(path)
    try:
        a.show_packet(6);assert a.current_id==6 and a.raw is None and '无法解压' in a.packet_note.get()
        messages=[];monkeypatch.setattr(messagebox,'showerror',lambda title,text:messages.append((title,text)))
        a.export_raw();assert messages and '无法解压' in messages[0][1]
    finally:a.close_app()


def test_selected_issue_filter_works_with_trends_and_bundle(tmp_path):
    import trends,zipfile
    path=analysis(tmp_path);r=issues.scan_signals(path,'1=1',[],['bounds'])
    try:
        db=issues.open_with_scan(path,r['path'])
        where='EXISTS (SELECT 1 FROM issue_scan.errors e WHERE e.packet_id=packets.id AND e.bounds=1)'
        traces,stats=trends.collect(db,['@length'],where,[])
        assert stats['rows']==3 and sum(len(x) for x in traces.values())==3
        target=tmp_path/'raw.zip';assert core.export_raw_bundle(db,target,where,[])==3
        with zipfile.ZipFile(target) as z:assert z.testzip() is None
        db.close()
    finally:os.unlink(r['path'])


def test_cancelled_scan_restores_controls_without_error_dialog(tmp_path,monkeypatch):
    from app import App,messagebox
    path=analysis(tmp_path);a=App();a.load_analysis(path)
    shown=[];monkeypatch.setattr(messagebox,'showerror',lambda *args,**kwargs:shown.append(args))
    def wait_for_cancel(path,where,args,cancel,progress):
        while not cancel.is_set():time.sleep(.01)
        raise InterruptedError('全部信号越界扫描已取消')
    monkeypatch.setattr(issues,'scan_all_bounds',wait_for_cancel)
    try:
        a.scan_all_signal_bounds();assert str(a.issue_scope_box['state'])=='disabled'
        a.cancel.set();deadline=time.monotonic()+5
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert not a.busy and not shown and '已取消' in a.status.get()
        assert str(a.issue_scope_box['state'])=='readonly'
    finally:a.close_app()


def test_current_scope_scan_invalidates_when_filters_change(tmp_path):
    from app import App
    path=analysis(tmp_path);a=App();a.load_analysis(path)
    try:
        a.issue_scope.set('当前车辆/频率/时间');a.change_issue_scope()
        a.chosen=['bounds'];a.refresh_chosen();a.scan_issue_signals();deadline=time.monotonic()+15
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert a.issue_scan_result and a.issue_scan_result['bounds']==3
        scan_path=Path(a.issue_scan_path)
        a.train.set('missing');a.apply_filter()
        assert a.total==0 and a.issue_scan_result is None and not scan_path.exists()
        assert a.issue_table.item('bounds','values')[1]=='未扫描'
    finally:a.close_app()


def test_issue_navigation_paginates_and_sorts_entire_result(tmp_path):
    from app import App
    src=tmp_path/'many.parquet';pq.write_table(pa.table({'data':[packet(b'\x01')]*205}),src)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':'b','type':'u8','byte_offset':5}]}]
    target=tmp_path/'many.railview';core.import_files([src],'data',p,target)
    a=App();a.load_analysis(target)
    try:
        a.scan_all_signal_bounds();deadline=time.monotonic()+20
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert a.issue_scan_result['bounds']==205
        a.issue_table.selection_set('bounds');a.select_issue();a.update()
        assert a.total==205 and len(a.packet_tree.get_children())==200
        a.move_page(1);assert len(a.packet_tree.get_children())==5
        a.sort_packets('id');a.sort_packets('id')
        assert a.packet_tree.get_children()[0]=='205'
    finally:a.close_app()

def test_unknown_signal_types_not_silently_marked_checked(tmp_path):
    src=tmp_path/'input.parquet';pq.write_table(pa.table({'data':[packet(b'\x01')]}),src)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':'x','type':'unsupported','source_type':'NEW','byte_offset':0}]}]
    target=tmp_path/'unknown.railview';core.import_files([src],'data',p,target)
    r=issues.scan_all_bounds(target,'1=1',[])
    try:assert r['unknown']==1 and r['bounds']==0 and r['scanned']==1
    finally:os.unlink(r['path'])
    r=issues.scan_signals(target,'1=1',[],['x'])
    try:assert r['other']==1 and r['bounds']==0
    finally:os.unlink(r['path'])

def test_cancelled_rescan_preserves_previous_completed_result(tmp_path,monkeypatch):
    from app import App
    path=analysis(tmp_path);a=App();a.load_analysis(path)
    try:
        a.scan_all_signal_bounds();deadline=time.monotonic()+10
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert a.issue_scan_result['bounds']==3
        previous=Path(a.issue_scan_path);a.chosen=['bounds'];a.refresh_chosen()
        def wait_for_cancel(path,where,args,ids,mode,cancel,progress):
            while not cancel.is_set():time.sleep(.01)
            raise InterruptedError('信号异常扫描已取消')
        monkeypatch.setattr(issues,'scan_signals',wait_for_cancel)
        a.scan_issue_signals();a.cancel.set();deadline=time.monotonic()+5
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.02)
        assert not a.busy and previous.exists() and a.issue_scan_result['kind']=='all_bounds'
        assert int(a.issue_table.item('bounds','values')[1])==3
    finally:a.close_app()


def test_scan_completion_feedback(tmp_path,monkeypatch):
    import app
    messages=[];monkeypatch.setattr(app.messagebox,'showinfo',lambda title,text,**kw:messages.append((title,text)))
    monkeypatch.setattr(app,'BASE',tmp_path)
    a=app.App();a.load_analysis(analysis(tmp_path));a.chosen=['bounds','other']
    try:
        a.scan_issue_signals();deadline=time.monotonic()+20
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.01)
        assert not a.busy and len(messages)==1
        title,text=messages[0];assert '完成' in title and '已检查报文：3' in text and '跳过报文：3' in text and '存在信号异常：3' in text
        messages.clear();a.begin_issue_scan(True,notify=False);deadline=time.monotonic()+20
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.01)
        assert not a.busy and not messages
    finally:a.close_app()


def test_bounds_cache_reused_for_same_analysis_and_invalidated_after_change(tmp_path, monkeypatch):
    from threading import Event
    import os

    target = analysis(tmp_path)
    cache = tmp_path / 'bounds-cache'
    first = issues.cached_all_bounds(target, cache, Event())
    assert first['kind'] == 'all_bounds'
    os.unlink(first['path'])

    def unwanted_scan(*args, **kwargs):
        raise AssertionError('cached result should be reused')
    monkeypatch.setattr(issues, 'scan_all_bounds', unwanted_scan)

    second = issues.cached_all_bounds(target, cache, Event())
    assert second['scanned'] == first['scanned']
    os.unlink(second['path'])
    stat = target.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    assert issues.cached_all_bounds(target, cache, Event(), scan_missing=False) is None


def test_background_bounds_can_cancel_without_blocking_analysis(tmp_path, monkeypatch):
    import threading
    import time
    import app as module

    target = analysis(tmp_path)
    started = threading.Event()

    def scan(path, cache, cancel, *, scan_missing):
        if scan_missing:
            started.set()
            assert cancel.wait(5)
            raise InterruptedError('cancelled')
        return None

    monkeypatch.setattr(issues, 'cached_all_bounds', scan)
    root = module.App()
    try:
        root.load_analysis(target, scan_bounds=True)
        assert started.wait(2) and not root.busy
        assert root.cancel_bounds_button.instate(['!disabled'])
        root.apply_filter()
        root.cancel_bounds_button.invoke()
        deadline = time.monotonic() + 3
        while root.bounds_job and time.monotonic() < deadline:
            root.update()
            time.sleep(.01)
        assert root.bounds_job is None and root.issue_scan_result is None
        assert not root.busy and root.cancel_bounds_button.instate(['disabled'])
    finally:
        root.close_app()
