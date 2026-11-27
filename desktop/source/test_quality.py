import os,sqlite3,threading
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
import core,quality
from test_core import packet


def test_quality_groups_gaps_duplicates_and_scope(tmp_path):
    src=tmp_path/'data.parquet';pq.write_table(pa.table({'data':[packet()]*7}),src)
    target=tmp_path/'a.railview';core.import_files([src],'data',core.default_protocol(),target)
    db=sqlite3.connect(target)
    for id,train,freq,stamp,status in [(1,'v1',50,0,'仅包头'),(2,'v1',50,500,'仅包头'),(3,'v1',50,500,'仅包头'),(4,'v1',50,1300,'长度待核对'),(5,'v1',50,None,'报文异常'),(6,'v2',None,0,'仅包头'),(7,'v2',None,20000,'仅包头')]:
        db.execute('update packets set train=?,frequency=?,epoch_ms=?,status=? where id=?',(train,freq,stamp,status,id))
    db.commit();db.close()
    r=quality.scan(target,'1=1',[])
    try:
        db=sqlite3.connect(r['path']);db.row_factory=sqlite3.Row;groups=db.execute('select * from groups order by id').fetchall()
        assert r['rows']==7 and len(groups)==2
        g=groups[0];assert (g['packets'],g['valid_time'],g['invalid_time'],g['duplicates'],g['gaps'],g['abnormal'])==(5,4,1,1,1,2)
        events=db.execute('select kind,elapsed_ms,packet_id,previous_id from events order by id').fetchall()
        assert [tuple(x) for x in events]==[('重复时间',0,3,2),('时间间断',800,4,3)]
        assert groups[1]['gaps']==0;db.close()
    finally:os.unlink(r['path'])
    scoped=quality.scan(target,'train=?',['v1'],factor=2.0)
    try:
        db=sqlite3.connect(scoped['path']);assert db.execute('select gaps from groups').fetchone()[0]==0;db.close()
    finally:os.unlink(scoped['path'])


def test_quality_cancel_removes_partial(tmp_path,monkeypatch):
    src=tmp_path/'data.parquet';pq.write_table(pa.table({'data':[packet()]}),src);target=tmp_path/'a.railview';core.import_files([src],'data',core.default_protocol(),target)
    original=quality.tempfile.mkstemp;monkeypatch.setattr(quality.tempfile,'mkstemp',lambda **kw:original(dir=tmp_path,**kw))
    cancel=threading.Event();cancel.set()
    with pytest.raises(InterruptedError):quality.scan(target,'1=1',[],cancel=cancel)
    assert not list(tmp_path.glob('rail-quality-*.sqlite'))


def test_quality_ui_drilldown_and_invalidation(tmp_path,monkeypatch):
    import time,app as module
    monkeypatch.setattr(module,'BASE',tmp_path)
    src=tmp_path/'gui.parquet';pq.write_table(pa.table({'data':[packet()]*4}),src)
    target=tmp_path/'gui.railview';core.import_files([src],'data',core.default_protocol(),target)
    db=sqlite3.connect(target)
    for i,stamp in enumerate((0,500,500,1300),1):db.execute("update packets set train='v1',frequency=50,epoch_ms=? where id=?",(stamp,i))
    db.commit();db.close()
    a=module.App();a.load_analysis(target)
    try:
        a.scan_quality();deadline=time.monotonic()+20
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.01)
        assert not a.busy and a.quality_path
        g=a.quality_groups.get_children();assert len(g)==1
        a.quality_groups.selection_set(g[0]);a.select_quality_group();events=a.quality_events.get_children();assert len(events)==2
        a.quality_events.selection_set(events[1]);a.open_quality_packet()
        assert a.packet_tree.selection()==('4',)
        a.quality_scope.set('当前车辆/频率/时间');a.scan_quality();deadline=time.monotonic()+20
        while a.busy and time.monotonic()<deadline:a.update();time.sleep(.01)
        old=a.quality_path;assert old and os.path.exists(old)
        a.train.set('v1');a.apply_filter();assert a.quality_path is None and not os.path.exists(old)
    finally:a.close_app()
