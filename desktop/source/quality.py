"""Streaming per-vehicle quality and time continuity analysis."""
from pathlib import Path
import os,sqlite3,tempfile
import core,issues


def is_time_gap(frequency, elapsed_ms, factor=1.5, *, protocol=None):
    period = core.frequency_ms(protocol or {}, frequency)
    return period is not None and elapsed_ms > period * factor


def scan(analysis_path,where,args,factor=1.5,cancel=None,progress=None):
    if not isinstance(factor,(int,float)) or not 1.0<=factor<=10.0:raise ValueError('间断判定倍数请输入 1 至 10')
    fd,path=tempfile.mkstemp(prefix='rail-quality-',suffix='.sqlite');os.close(fd)
    db=None;out=None
    try:
        db=core.open_db(analysis_path)
        protocol = core.metadata(db)['protocol']
        total=db.execute('SELECT count(*) FROM packets WHERE '+where,args).fetchone()[0]
        out=sqlite3.connect(path)
        out.executescript('''CREATE TABLE groups(id INTEGER PRIMARY KEY,train TEXT,frequency INTEGER,packets INTEGER,valid_time INTEGER,invalid_time INTEGER,first_ms INTEGER,last_ms INTEGER,duplicates INTEGER,gaps INTEGER,abnormal INTEGER);
        CREATE TABLE events(id INTEGER PRIMARY KEY,group_id INTEGER,kind TEXT,start_ms INTEGER,end_ms INTEGER,elapsed_ms INTEGER,packet_id INTEGER,previous_id INTEGER);
        CREATE INDEX events_group ON events(group_id,id);''')
        query='SELECT id,train,frequency,epoch_ms,status FROM packets WHERE ('+where+') ORDER BY train IS NULL,train,frequency IS NULL,frequency,epoch_ms IS NULL,epoch_ms,id'
        key=None;group=None;group_id=0;previous_time=previous_id=None
        def save(g):
            if g:out.execute('INSERT INTO groups VALUES (?,?,?,?,?,?,?,?,?,?,?)',tuple(g))
        for i,r in enumerate(db.execute(query,args)):
            if cancel and cancel.is_set():raise InterruptedError('数据质量检查已取消')
            if progress and i%1000==0:progress(i,total)
            k=(r['train'],r['frequency'])
            if group is None or k!=key:
                save(group);group_id+=1;key=k;previous_time=previous_id=None
                group=[group_id,r['train'],r['frequency'],0,0,0,None,None,0,0,0]
            group[3]+=1
            if r['status'] in issues.PACKET_STATUSES:group[10]+=1
            stamp=r['epoch_ms']
            if stamp is None:group[5]+=1;continue
            group[4]+=1
            if group[6] is None:group[6]=stamp
            group[7]=stamp
            if previous_time is not None:
                delta=stamp-previous_time
                if delta==0:
                    group[8]+=1;out.execute('INSERT INTO events(group_id,kind,start_ms,end_ms,elapsed_ms,packet_id,previous_id) VALUES (?,?,?,?,?,?,?)',(group_id,'重复时间',previous_time,stamp,delta,r['id'],previous_id))
                elif is_time_gap(r['frequency'],delta,factor,protocol=protocol):
                    group[9]+=1;out.execute('INSERT INTO events(group_id,kind,start_ms,end_ms,elapsed_ms,packet_id,previous_id) VALUES (?,?,?,?,?,?,?)',(group_id,'时间间断',previous_time,stamp,delta,r['id'],previous_id))
            previous_time,previous_id=stamp,r['id']
            if (i+1)%5000==0:out.commit()
        save(group)
        if cancel and cancel.is_set():raise InterruptedError('数据质量检查已取消')
        out.commit();return {'path':path,'rows':total,'groups':group_id,'factor':factor}
    except BaseException:
        if out is not None:out.close();out=None
        if db is not None:db.close();db=None
        if os.path.exists(path):os.unlink(path)
        raise
    finally:
        if out is not None:out.close()
        if db is not None:db.close()
