"""Offline packet issue summaries and explicit, cancellable selected-signal scans."""
from pathlib import Path
import os
import sqlite3
import tempfile
import zlib
import core

PACKET_STATUSES=('报文异常','长度待核对','协议未匹配','车辆未匹配','字段异常')
SCAN_EXCLUDE=('报文异常','协议未匹配','车辆未匹配')


def packet_counts(db,where='1=1',args=()):
    predicates=["status IN ('报文异常','长度待核对','协议未匹配','车辆未匹配','字段异常')",
                "status='报文异常'",
                "(status='长度待核对' OR (status IN ('协议未匹配','车辆未匹配') AND error LIKE '包头声明长度 %'))",
                "status='协议未匹配'","status='车辆未匹配'","status='字段异常'"]
    columns=','.join('COALESCE(SUM(CASE WHEN '+condition+' THEN 1 ELSE 0 END),0)' for condition in predicates)
    row=db.execute('SELECT '+columns+' FROM packets WHERE ('+where+')',args).fetchone()
    return dict(zip(('全部',*PACKET_STATUSES),row))


def attach_scan(db,path):
    db.execute('ATTACH DATABASE ? AS issue_scan',(Path(path).resolve().as_uri()+'?mode=ro',))


def open_with_scan(path,scan_path=None):
    db=core.open_db(path)
    try:
        if scan_path:attach_scan(db,scan_path)
        return db
    except Exception:
        db.close();raise


def scan_signals(analysis_path,where,args,ids,mode='parsed',cancel=None,progress=None):
    if not ids:raise ValueError('请先添加需要扫描的关注信号')
    fd,path=tempfile.mkstemp(prefix='rail-signal-issues-',suffix='.sqlite');os.close(fd)
    db=None;result_db=None
    try:
        db=core.open_db(analysis_path);decoder=core.Decoder(core.metadata(db)['protocol'],mode)
        excluded=','.join('?' for _ in SCAN_EXCLUDE)
        query='('+where+') AND (status IS NULL OR status NOT IN ('+excluded+'))'
        parameters=[*args,*SCAN_EXCLUDE]
        total=db.execute('SELECT count(*) FROM packets WHERE '+query,parameters).fetchone()[0]
        result_db=sqlite3.connect(path)
        result_db.execute('CREATE TABLE errors(packet_id INTEGER PRIMARY KEY, bounds INTEGER NOT NULL, other INTEGER NOT NULL, details TEXT NOT NULL)')
        bad=bounds=other=not_applicable=0
        for i,row in enumerate(db.execute('SELECT id,raw FROM packets WHERE '+query,parameters)):
            if cancel and cancel.is_set():raise InterruptedError('信号异常扫描已取消')
            if progress and i%500==0:progress(i,total)
            try:values,errors=decoder.decode(zlib.decompress(row['raw']),ids)
            except Exception as exc:values={};errors=['报文解压或解析失败：'+str(exc)]
            if not values and not errors:not_applicable+=1
            if errors:
                is_bounds=any('越界' in e for e in errors)
                is_other=any('越界' not in e for e in errors)
                result_db.execute('INSERT INTO errors VALUES (?,?,?,?)',(row['id'],int(is_bounds),int(is_other),'\n'.join(errors)))
                bad+=1;bounds+=int(is_bounds);other+=int(is_other)
            if (i+1)%1000==0:result_db.commit()
        if cancel and cancel.is_set():raise InterruptedError('信号异常扫描已取消')
        result_db.commit()
        return {'path':path,'scanned':total,'packets':bad,'bounds':bounds,'other':other,'signals':len(ids),'mode':mode,'not_applicable':not_applicable}
    except BaseException:
        if result_db is not None:result_db.close();result_db=None
        if db is not None:db.close();db=None
        if os.path.exists(path):os.unlink(path)
        raise
    finally:
        if result_db is not None:result_db.close()
        if db is not None:db.close()

def scan_all_bounds(analysis_path,where,args,cancel=None,progress=None):
    """Check every applicable signal's byte extent, without computing signal values."""
    import bisect
    fd,path=tempfile.mkstemp(prefix='rail-signal-issues-',suffix='.sqlite');os.close(fd)
    db=None;result_db=None
    try:
        db=core.open_db(analysis_path);protocol=core.metadata(db)['protocol'];groups=[];unknown=0;signal_count=0
        for m in protocol.get('messages',[]):
            extents=[]
            for f in m['signals']:
                signal_count+=1;typ=f['type']
                if typ=='unsupported':unknown+=1;continue
                if typ=='bits_msb':
                    size=(f['bit_length']+7-f.get('bit_offset',0)+7)//8
                else:size=core.TYPES.get(typ,f.get('length',0))
                if not size:unknown+=1;continue
                extents.append((f['byte_offset']+size,f['id'],f.get('name',f['id'])))
            extents.sort();groups.append((m,[x[0] for x in extents],extents))
        excluded=','.join('?' for _ in SCAN_EXCLUDE)
        query='('+where+') AND (status IS NULL OR status NOT IN ('+excluded+'))';parameters=[*args,*SCAN_EXCLUDE]
        total=db.execute('SELECT count(*) FROM packets WHERE '+query,parameters).fetchone()[0]
        result_db=sqlite3.connect(path)
        result_db.execute('CREATE TABLE errors(packet_id INTEGER PRIMARY KEY, bounds INTEGER NOT NULL, other INTEGER NOT NULL, details TEXT NOT NULL)')
        bad=bounds=other=unmatched=0
        for i,row in enumerate(db.execute('SELECT id,raw FROM packets WHERE '+query,parameters)):
            if cancel and cancel.is_set():raise InterruptedError('全部信号越界扫描已取消')
            if progress and i%500==0:progress(i,total)
            try:
                h=core.parse_header(zlib.decompress(row['raw']),protocol.get('format','sz12'))
                mapping=protocol.get('vehicle_mapping',{}).get(h['project']+h['train'],{})
                count=0;examples=[];matched=False
                for m,ends,extents in groups:
                    if m['frequency']!=h['frequency'] or ('protocol_id' in m and m['protocol_id']!=mapping.get('protocol_id')):continue
                    if m.get('package_order',h.get('package_order',1))!=h.get('package_order',1):continue
                    if m.get('project',h['project'])!=h['project'] or m.get('train',h['train'])!=h['train']:continue
                    matched=True;first=bisect.bisect_right(ends,h['payload_length']);count+=len(extents)-first
                    examples.extend(f'{x[2]} [{x[1]}]' for x in extents[first:first+max(0,5-len(examples))])
                is_bounds=count>0;is_other=not matched
                if not matched:unmatched+=1
                details=(f'{count} 个协议信号超过有效载荷范围；示例：'+', '.join(examples)) if is_bounds else ('未匹配协议分组，无法检查信号边界' if is_other else '')
            except Exception as exc:
                is_bounds=False;is_other=True;details='报文读取或包头解析失败：'+str(exc)
            if is_bounds or is_other:
                result_db.execute('INSERT INTO errors VALUES (?,?,?,?)',(row['id'],int(is_bounds),int(is_other),details))
                bad+=1;bounds+=int(is_bounds);other+=int(is_other)
            if (i+1)%1000==0:result_db.commit()
        if cancel and cancel.is_set():raise InterruptedError('全部信号越界扫描已取消')
        result_db.commit()
        return {'path':path,'scanned':total,'packets':bad,'bounds':bounds,'other':other,'signals':signal_count,'mode':'parsed',
                'kind':'all_bounds','unknown':unknown,'unmatched':unmatched}
    except BaseException:
        if result_db is not None:result_db.close();result_db=None
        if db is not None:db.close();db=None
        if os.path.exists(path):os.unlink(path)
        raise
    finally:
        if result_db is not None:result_db.close()
        if db is not None:db.close()
