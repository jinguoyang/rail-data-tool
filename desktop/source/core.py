"""Offline SZ12 packet reader. No network access or executable protocol expressions."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import struct
import threading
import tempfile
import zipfile
import zlib
from datetime import datetime, timezone, timedelta

import pyarrow.parquet as pq
from transforms import compile_transform, transform

TZ = timezone(timedelta(hours=8))
APP_ID = 0x50484D31
TYPES = {'u8':1,'s8':1,'u16':2,'s16':2,'u32':4,'s32':4,
         'u64':8,'s64':8,'f32':4,'f64':8,'bool':1}
HEADER_SIGNALS = [
    {'id':'@frequency','name':'包频率编码','unit':'','type':'u32'},
    {'id':'@length','name':'有效载荷长度','unit':'byte','type':'u32'},
]


def default_protocol():
    return {'format':'sz12','name':'深圳12号线 · 仅包头','version':'1.0',
            'timezone':'+08:00','messages':[]}


def frequency_ms(protocol, code):
    if not isinstance(code, int) or code <= 0:
        return None
    if protocol.get('format') == 'collection':
        periods = {frequency_ms(entry['protocol'], code) for entry in protocol['entries']
                   if any(group['frequency'] == code for group in entry['protocol'].get('messages', []))}
        return periods.pop() if len(periods) == 1 else None
    if 'frequency_periods' in protocol:
        return protocol['frequency_periods'].get(str(code))
    return code * 10


def frequency_label(protocol, code):
    period = frequency_ms(protocol, code)
    return f'{period} ms' if period is not None else f'编码 {code}'


def packet_protocol_id(protocol, mapping=None):
    if mapping is not None:
        return mapping.get('protocol_id')
    if not protocol.get('vehicle_mapping'):
        return protocol.get('default_protocol_id')
    return None


def validate_protocol(p):
    if isinstance(p,dict) and p.get('format')=='collection':
        from protocol_collection import validate
        validate(p)
        return p
    if not isinstance(p, dict) or p.get('format') not in ('sz12','sz6b','sz3','sz6','custom'):
        raise ValueError('不支持的协议包头格式')
    if p.get('format')=='custom':
        from packet_layout import definitions
        definitions(p)
    if 'frequency_periods' in p:
        periods = p['frequency_periods']
        if not isinstance(periods, dict) or any(not str(code).isdigit() or type(ms) is not int or ms <= 0
                                               for code, ms in periods.items()):
            raise ValueError('报文类型码和周期映射无效')
    if p.get('timezone', '+08:00') != '+08:00':
        raise ValueError('首版时间口径固定为 UTC+08:00')
    if not isinstance(p.get('messages', []), list):
        raise ValueError('messages 必须为数组')
    ids = set()
    for message in p.get('messages', []):
        if not isinstance(message.get('signals'), list):
            raise ValueError('每个 messages 项必须包含 signals 数组')
        if 'frequency' not in message:
            raise ValueError('每组信号必须明确 frequency，禁止无意套用其他频率')
        if not isinstance(message['frequency'], int) or not 0 <= message['frequency'] <= 0xffffff:
            raise ValueError('frequency 必须为 0..16777215 的整数')
        for f in message['signals']:
            fid = f.get('id', '')
            if not isinstance(fid,str) or not fid or fid.startswith('@') or fid in ids:
                raise ValueError('信号 id 必须非空、全局唯一且不能以 @ 开头')
            ids.add(fid)
            typ = f.get('type')
            if typ not in {*TYPES, 'ascii', 'bytes', 'bits_msb', 'unsupported'}:
                raise ValueError(f'{fid}: 不支持类型 {typ}')
            if type(f.get('byte_offset')) is not int or f['byte_offset'] < 0:
                raise ValueError(f'{fid}: byte_offset 必须是从载荷起点起算的非负整数')
            if f.get('endian', 'big') not in ('big','little'):
                raise ValueError(f'{fid}: endian 必须为 big/little')
            if typ in ('ascii','bytes') and (type(f.get('length')) is not int or not 1 <= f['length'] <= 65535):
                raise ValueError(f'{fid}: length 必须为 1..65535')
            if typ in ('bool', 'bits_msb'):
                if type(f.get('bit_offset',0)) is not int or not 0 <= f.get('bit_offset',0) <= 7:
                    raise ValueError(f'{fid}: bit_offset 必须为 0..7')
            if typ == 'bits_msb' and (type(f.get('bit_length')) is not int or not 1 <= f['bit_length'] <= 64):
                raise ValueError(f'{fid}: bit_length 必须为 1..64')
            for key, default in [('scale',1),('bias',0)]:
                if not isinstance(f.get(key,default),(int,float)) or not math.isfinite(f.get(key,default)):
                    raise ValueError(f'{fid}: {key} 必须为有限数字')
            if 'enum' in f and (not isinstance(f['enum'],dict) or any(not isinstance(v,str) for v in f['enum'].values())):
                raise ValueError(f'{fid}: enum 必须是值到文字的映射')
            if 'parse_function' in f or 'expression' in f:
                raise ValueError(f'{fid}: 不执行 Java/脚本表达式，请转换为 scale、bias 或专用解析实现')
            if f.get('transform_script'):
                compile_transform(f['transform_script'])
    return p


def load_protocol(path):
    return validate_protocol(json.loads(Path(path).read_text(encoding='utf-8-sig')))


def signal_defs(protocol):
    return HEADER_SIGNALS + [f for m in protocol.get('messages',[]) for f in m['signals']]


def inspect_file(path):
    with pq.ParquetFile(path) as p:
        return {'path':str(Path(path).resolve()),'size':Path(path).stat().st_size,
                'rows':p.metadata.num_rows,'groups':p.num_row_groups,
                'uncompressed':sum(p.metadata.row_group(i).total_byte_size for i in range(p.num_row_groups)),
                'columns':[(f.name,str(f.type)) for f in p.schema_arrow]}


def parse_protocol_header(raw, protocol):
    if protocol.get('format')=='collection':
        from protocol_collection import select
        return select(raw,protocol)[1]
    if protocol.get('format')=='custom':
        from packet_layout import parse_protocol
        return parse_protocol(raw,protocol)
    return parse_header(raw,protocol.get('format','sz12'))


def split_protocol_packets(raw,protocol):
    if protocol.get('format')=='collection':
        from protocol_collection import split
        return split(raw,protocol)
    if protocol.get('format')=='custom':
        from packet_layout import split
        return split(raw,protocol)
    return split_packets(raw,protocol.get('format','sz12'))


def parse_header(raw, fmt="sz12"):
    if fmt in ("sz3","sz6"): return parse_other_header(raw,fmt)
    if len(raw) < 33:
        raise ValueError(f'报文过短：{len(raw)} 字节，至少需要 33 字节')
    if raw[:3] != bytes.fromhex('AAABAC'):
        raise ValueError('包头不是 AA AB AC')
    payload_length = int.from_bytes(raw[26:28],'big')
    expected = 28 + payload_length + 5
    if len(raw) != expected:
        raise ValueError(f'报文长度不符：声明 {payload_length}，总长应为 {expected}，实际 {len(raw)}')
    if raw[-3:] != bytes.fromhex('BABBBC'):
        raise ValueError('包尾不是 BA BB BC')
    millis = raw[24] * 100 + raw[25]
    if millis > 999:
        raise ValueError(f'毫秒值非法：{millis}')
    try:
        dt = datetime(2000+raw[18],*raw[19:24],millis*1000,tzinfo=TZ)
        project = raw[6:12].decode('ascii').strip('\x00 ')
        train = raw[12:18].decode('ascii').strip('\x00 ')
    except (ValueError,UnicodeError) as e:
        raise ValueError(f'包头时间或车辆编码非法：{e}') from e
    return {'time':dt.isoformat(sep=' ',timespec='milliseconds')[:23],
            'epoch_ms':round(dt.timestamp()*1000),'project':project,'train':train,
            'frequency':int.from_bytes(raw[3:6],'big'),'payload_length':payload_length,
            'checksum':raw[-5:-3].hex().upper()}


def parse_other_header(raw,fmt):
    if not raw.startswith(bytes.fromhex('AAABAC')): raise ValueError('包头不是 AA AB AC')
    if fmt=='sz6' and raw[3:6]!=bytes.fromhex('AAAAAA'): raise ValueError('报文车种标识与深圳6号线协议不匹配')
    end=len(raw)-1 if fmt=='sz3' and raw.endswith(bytes.fromhex('BABBBC0A')) else len(raw)
    if end<54 or raw[end-3:end]!=bytes.fromhex('BABBBC'): raise ValueError('报文截断或包尾不是 BA BB BC')
    try:
        project=raw[6:12].decode('ascii').strip('\x00 '); train=raw[12:18].decode('ascii').strip('\x00 ')
        if fmt=='sz3':
            millis=raw[30]*100+raw[31]
            if millis>999: raise ValueError('毫秒非法')
            dt=datetime(2000+raw[24],*raw[25:30],millis*1000,tzinfo=TZ)
            start,tail,freq,order=33,5,int.from_bytes(raw[3:6],'big'),raw[22]
            declared=int.from_bytes(raw[32:34],'big')
        else:
            dt=datetime(2000+raw[28],*raw[29:34],raw[34]*100000,tzinfo=TZ)
            start,tail,freq,order=49,4,50,0
            declared=int.from_bytes(raw[18:20],'little')
    except (ValueError,UnicodeError,IndexError) as e: raise ValueError(f'包头时间或车辆编码非法：{e}') from e
    return {'time':dt.isoformat(sep=' ',timespec='milliseconds')[:23], 'epoch_ms':round(dt.timestamp()*1000),
            'project':project,'train':train,'frequency':freq,'package_order':order,
            'payload_length':end-start-tail,'declared_length':declared,'payload_start':start,'packet_end':end,'tail_length':tail}


def split_packets(raw, fmt="sz12"):
    if fmt in ("sz3","sz6"):
        if not raw:
            yield 0,b'', '空报文'; return
        magic=bytes.fromhex('AAABAC');tail=bytes.fromhex('BABBBC');pos=0
        while pos<len(raw):
            rest=raw[pos:]
            if not rest.startswith(magic):
                yield pos,rest,'无法定位完整包头；剩余字节已保留，不跨记录拼包'; return
            end=len(rest); cursor=0
            while True:
                boundary=rest.find(tail,cursor)
                if boundary<0:break
                after=boundary+3
                if fmt=='sz3' and rest[after:after+1]==b'\n':after+=1
                if rest[after:after+3]==magic:
                    try:parse_other_header(rest[:after],fmt)
                    except ValueError:cursor=boundary+1;continue
                    end=after;break
                cursor=boundary+1
            segment=rest[:end]
            try:parse_other_header(segment,fmt);error=''
            except ValueError as e:error=str(e)
            yield pos,segment,error
            pos+=end
        return
    """Never searches/resynchronizes past corruption; preserves the unparsed remainder."""
    pos = 0
    if not raw:
        yield 0, b'', '空报文'
    while pos < len(raw):
        rest = raw[pos:]
        if len(rest) < 28 or rest[:3] != bytes.fromhex('AAABAC'):
            yield pos, rest, '无法定位完整包头；剩余字节已保留，不跨记录拼包'
            break
        size = 28 + int.from_bytes(rest[26:28],'big') + 5
        if size > len(rest):
            yield pos, rest, f'截断报文：应有 {size} 字节，剩余 {len(rest)}；不跨记录拼包'
            break
        yield pos, rest[:size], ''
        pos += size


def decode_field(payload, f, base_offset=28, raw_only=False):
    off, typ = f['byte_offset'], f['type']
    if not raw_only and f.get('unavailable_script'): raise ValueError('协议解析脚本不受支持，不能安全计算')
    if typ == 'unsupported':
        raise ValueError('未支持的 FastParse 数据类型：'+f.get('source_type','未知'))
    endian = f.get('endian','big')
    if typ == 'bits_msb':
        high, bits = f.get('bit_offset',0), f['bit_length']
        size = (bits + 7-high + 7)//8
    else:
        size = TYPES.get(typ, f.get('length',0))
    if off+size > len(payload):
        raise ValueError(f'字段越界：偏移 {off}，需 {size} 字节，载荷 {len(payload)}')
    b = payload[off:off+size]
    if typ == 'ascii':
        value = b.decode('ascii').rstrip('\x00')
    elif typ == 'bytes':
        value = b.hex(' ').upper()
    elif typ == 'bool':
        value = (b[0] >> f.get('bit_offset',0)) & 1
    elif typ == 'bits_msb':
        shift = size*8 - (7-high) - bits
        value = (int.from_bytes(b,'big') >> shift) & ((1<<bits)-1)
    elif typ.startswith('f'):
        value = struct.unpack(('>' if endian=='big' else '<') + ('f' if typ=='f32' else 'd'),b)[0]
    else:
        value = int.from_bytes(b,endian,signed=typ.startswith('s'))
    raw_value = value
    display = ''
    if not raw_only and f.get('transform_script'):
        inp=[x if x<128 else x-256 for x in b] if typ=='bytes' else value
        value,display=transform(f['transform_script'],inp)
    if isinstance(value,(int,float)):
        if not raw_only: value = value*f.get('scale',1)+f.get('bias',0)
        if not math.isfinite(value):
            raise ValueError('结果为 NaN/Infinity')
    label = '' if raw_only else f.get('enum',{}).get(str(raw_value),'')
    return {'value':value,'raw':raw_value,'label':label,'display':display,'offset':base_offset+off,'length':size}


def matching_message_groups(h, protocol):
    fmt = protocol.get('format', 'sz12')
    mapping = protocol.get('vehicle_mapping', {}).get(h['project'] + h['train'])
    protocol_id = packet_protocol_id(protocol, mapping)
    return [m for m in protocol.get('messages',[]) if m['frequency']==h['frequency']
               and ('protocol_id' not in m or str(m['protocol_id'])==str(protocol_id))
               and m.get('package_order',h.get('package_order',1))==h.get('package_order',1)
               and m.get('project',h['project'])==h['project']
               and m.get('train',h['train'])==h['train']
               and (fmt!='custom' or m.get('header_id',h.get('header_id'))==h.get('header_id'))]


def decode_packet(raw, protocol, selected_ids=None):
    if protocol.get('format')=='collection':
        from protocol_collection import decode
        return decode(raw,protocol,selected_ids)
    fmt=protocol.get('format','sz12')
    h = parse_protocol_header(raw,protocol)
    vals = {'@frequency':{'value':h['frequency'],'raw':h['frequency'],'label':'','offset':h.get('frequency_offset',3),'length':h.get('frequency_length',3)},
            '@length':{'value':h['payload_length'],'raw':h.get('declared_length',h['payload_length']),'label':'','offset':h.get('length_offset',{'sz3':32,'sz6':18}.get(fmt,26)),'length':h.get('length_width',2)}}
    mapping=protocol.get('vehicle_mapping',{}).get(h['project']+h['train'])
    h['vehicle_code']=mapping.get('vehicle_code') if mapping else None
    matched = matching_message_groups(h, protocol)
    errors = []
    fields = [f for m in matched for f in m['signals']]
    if selected_ids is not None:
        fields=[f for f in fields if f['id'] in selected_ids]
    for f in fields:
        try:
            start=h.get('payload_start',28); end=h.get('packet_end',len(raw))-h.get('tail_length',5)
            vals[f['id']] = decode_field(raw[start:end],f,start)
        except (ValueError,OverflowError,struct.error) as e:
            errors.append(f"{f['id']}: {e}")
    state = '字段异常' if errors else ('解析完成' if fields else '仅包头')
    return h, vals, state, '\n'.join(errors)


def protocol_digest(protocol):
    canonical = json.dumps(protocol,ensure_ascii=False,sort_keys=True)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def create_db(path, protocol, sources):
    # Exclusive creation prevents accidental replacement of an existing analysis.
    with open(path,'xb'):
        pass
    db = sqlite3.connect(path)
    db.execute(f'PRAGMA application_id={APP_ID}')
    db.execute('PRAGMA user_version=1')
    db.executescript('''
      CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
      CREATE TABLE packets(id INTEGER PRIMARY KEY,source TEXT,row_no INTEGER,part INTEGER,
        byte_offset INTEGER,time TEXT,epoch_ms INTEGER,project TEXT,train TEXT,frequency INTEGER,
        payload_length INTEGER,status TEXT,error TEXT,raw BLOB,vals TEXT,
        hdfs_source TEXT,hdfs_row INTEGER);
      CREATE INDEX packet_time ON packets(epoch_ms,id);
      CREATE INDEX packet_vehicle ON packets(train,frequency,epoch_ms);
      CREATE INDEX packet_status ON packets(status);
    ''')
    for k,v in {'protocol':protocol,'sources':sources,'state':'处理中',
                'created':datetime.now(TZ).isoformat(),
                'protocol_sha256':protocol_digest(protocol),
                'integrity':('按协议头配置核验报文边界；未配置的校验不执行' if protocol.get('format') in ('custom','collection') else '已检查包头及包尾；声明长度存在差异时标为待核对；校验码未验证' if protocol.get('format') in ('sz3','sz6') else '已检查包头、声明长度和包尾；校验码未验证'),
                'timezone':'UTC+08:00','order':'保留源文件、行号和包序号；不去重，不跨行组包'}.items():
        db.execute('INSERT INTO meta VALUES (?,?)',(k,json.dumps(v,ensure_ascii=False)))
    db.commit()
    return db


def import_files(paths, column, protocol, target, cancel=None, progress=None):
    validate_protocol(protocol)
    sources = [inspect_file(p) for p in paths]
    if not sources:
        raise ValueError('请先选择 Parquet 文件')
    for s in sources:
        types = dict(s['columns'])
        if column not in types or not ('binary' in types[column]):
            raise ValueError(f"{Path(s['path']).name}: {column} 必须是 binary 类型")
    total = sum(s['rows'] for s in sources)
    db = create_db(target,protocol,sources)
    rows, packets, bad = 0,0,0
    state = '完成'
    try:
        for source in sources:
            row_no = 0
            with pq.ParquetFile(source['path']) as p:
                names = set(p.schema_arrow.names)
                has_origin = column == 'data' and {'source_file','source_row'} <= names
                columns = [column,'source_file','source_row'] if has_origin else [column]
                for batch in p.iter_batches(batch_size=128,columns=columns):
                    for index,item in enumerate(batch.column(0)):
                        if cancel and cancel.is_set():
                            state = '已取消（部分结果）'
                            break
                        row_no += 1
                        raw = item.as_py()
                        hdfs_source = batch.column(1)[index].as_py() if has_origin else None
                        hdfs_row = batch.column(2)[index].as_py() if has_origin else None
                        if not isinstance(hdfs_source,str) or type(hdfs_row) is not int or hdfs_row < 1:
                            hdfs_source,hdfs_row = None,None
                        if raw is None:
                            parts = [(0,b'','原始字段为 NULL')]
                        else:
                            parts = split_protocol_packets(raw,protocol)
                        for part,(offset,packet,err) in enumerate(parts,1):
                            h,vals,status = {},{},'报文异常'
                            if not err:
                                try:
                                    # Build packet index first, decode requested signals on demand.
                                    h,vals,status,err = decode_packet(packet,{**protocol,'messages':[]},set())
                                    if protocol.get('format')=='sz3' and h['declared_length']!=h['payload_length']:
                                        status='长度待核对';err=f"包头声明长度 {h['declared_length']}，当前记录载荷 {h['payload_length']}；未按声明长度截取，请核对协议。"
                                    vehicle_mapping=h.get('_vehicle_mapping',protocol.get('vehicle_mapping',{}))
                                    mapping=vehicle_mapping.get(h['project']+h['train'])
                                    if mapping:
                                        h['train']=mapping['vehicle_code']
                                    pid = packet_protocol_id(protocol, mapping)
                                    if mapping or pid is not None:
                                        order = h.get('package_order', 1)
                                        if protocol.get('messages') and not any(str(m.get('protocol_id',pid))==str(pid) and m['frequency']==h['frequency'] and m.get('package_order',order)==order for m in protocol['messages']):
                                            status='协议未匹配';err=(err+'；' if err else '')+f'车辆协议 {pid}、频率 {h["frequency"]}、包序号 {order} 不在选定协议中。'
                                    elif vehicle_mapping:
                                        status='车辆未匹配';err=(err+'；' if err else '')+f'项目 {h["project"]}、原始车辆 {h["train"]} 不在协议映射中。'
                                except (ValueError,OverflowError) as e:
                                    err = str(e)
                            bad += status in ('报文异常','字段异常','长度待核对','协议未匹配','车辆未匹配')
                            db.execute('INSERT INTO packets VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                (source['path'],row_no,part,offset,h.get('time'),h.get('epoch_ms'),
                                 h.get('project'),h.get('train'),h.get('frequency'),h.get('payload_length'),
                                 status,err,zlib.compress(packet,1),json.dumps(vals,ensure_ascii=False),hdfs_source,hdfs_row))
                            packets += 1
                        rows += 1
                    db.commit()
                    if progress:
                        progress(rows,total,packets,bad)
                    if cancel and cancel.is_set():
                        break
            if cancel and cancel.is_set():
                break
    except Exception as e:
        state = '失败（部分结果）'
        db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',('fatal_error',json.dumps(str(e),ensure_ascii=False)))
        raise
    finally:
        for k,v in {'state':state,'rows_read':rows,'packets':packets,'errors':bad}.items():
            db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(k,json.dumps(v,ensure_ascii=False)))
        db.commit()
        db.close()
    return {'rows':rows,'packets':packets,'errors':bad,'state':state}


def open_db(path):
    db = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)
    db.row_factory = sqlite3.Row
    if db.execute('PRAGMA application_id').fetchone()[0] != APP_ID or db.execute('PRAGMA user_version').fetchone()[0]!=1:
        db.close()
        raise ValueError('不是支持的车辆离线分析文件')
    return db


def metadata(db):
    return {r[0]:json.loads(r[1]) for r in db.execute('SELECT key,value FROM meta')}


def filters(train='',frequency='',start='',end='',errors_only=False):
    terms, args = ['1=1'],[]
    if train:
        vals=[train] if isinstance(train,str) else list(train)
        terms.append('train IN ('+','.join('?' for _ in vals)+')');args.extend(vals)
    if frequency:
        vals=[frequency] if isinstance(frequency,str) else list(frequency)
        terms.append('frequency IN ('+','.join('?' for _ in vals)+')');args.extend(int(v) for v in vals)
    for val,op in [(start,'>='),(end,'<=')]:
        if val:
            try:
                dt=datetime.fromisoformat(val)
            except ValueError as e:
                raise ValueError('时间请输入 YYYY-MM-DD HH:MM:SS[.毫秒]') from e
            if dt.tzinfo is None: dt=dt.replace(tzinfo=TZ)
            terms.append(f'epoch_ms {op} ?'); args.append(round(dt.timestamp()*1000))
    if start and end and args[-2]>args[-1]:
        raise ValueError('开始时间不能晚于结束时间')
    if errors_only:
        terms.append("status IN ('报文异常','字段异常','长度待核对','协议未匹配','车辆未匹配')")
    return ' AND '.join(terms),args


def page(db, where='1=1',args=(),page_no=0,size=200,sort='time',descending=False):
    columns={'id':'id','time':'epoch_ms','train':'train','freq':'frequency','size':'payload_length','status':'status','source':'source','row':'row_no','part':'part'}
    if sort not in columns: raise ValueError('不支持的排序列')
    col=columns[sort]; direction='DESC' if descending else 'ASC'
    count=db.execute('SELECT count(*) FROM packets WHERE '+where,args).fetchone()[0]
    data=db.execute('SELECT id,time,train,frequency,payload_length,status,error,row_no,part,source FROM packets WHERE '+where+
                    f' ORDER BY {col} IS NULL,{col} {direction},id {direction} LIMIT ? OFFSET ?',[*args,size,page_no*size]).fetchall()
    return count,data


def header_details(raw,fmt='sz12'):
    if fmt=='sz3':
        definitions=[('包头标识',0,3),('频率编码',3,3),('项目编码',6,6),('原始车辆编码',12,6),('包序列号',18,4),('包序号',22,1),('总帧数',23,1),('年',24,1),('月',25,1),('日',26,1),('时',27,1),('分',28,1),('秒',29,1),('毫秒',30,2),('声明长度',32,2)]
    elif fmt=='sz6':
        definitions=[('包头标识',0,3),('车种区分位',3,3),('项目编码',6,6),('原始车辆编码',12,6),('声明长度（小端）',18,2),('年',28,1),('月',29,1),('日',30,1),('时',31,1),('分',32,1),('秒',33,1),('十分之一秒',34,1)]
    else: definitions=[('包头标识',0,3),('频率编码',3,3),('项目编码',6,6),('原始车辆编码',12,6),
                 ('年',18,1),('月',19,1),('日',20,1),('时',21,1),('分',22,1),('秒',23,1),
                 ('毫秒',24,2),('有效载荷长度',26,2)]
    result=[]
    for name,offset,length in definitions:
        b=raw[offset:offset+length]; value='不完整'
        if len(b)==length:
            if offset==0:value=b.hex(' ').upper()
            elif offset in (6,12):value=b.decode('ascii',errors='replace').strip('\x00 ')
            elif name=='毫秒':value=b[0]*100+b[1]
            elif name=='声明长度（小端）':value=int.from_bytes(b,'little')
            else:value=int.from_bytes(b,'big')+(2000 if name=='年' else 0)
        result.append((name,{'value':value,'raw':b.hex(' ').upper(),'offset':offset,'length':len(b)}))
    return result


def chart_points(db,fid,where,args,max_points=1800,cancel=None,progress=None):
    """Envelope sampling keeps min/max spikes. Separate traces by train and frequency."""
    count=db.execute('SELECT count(*) FROM packets WHERE '+where,args).fetchone()[0]
    bucket=max(1,math.ceil(count/max(1,max_points//4)))
    traces={}
    stats={'numeric':0,'unmatched':0,'field_errors':0,'nonnumeric':0}
    pending={}
    def flush(key):
        p=pending.pop(key,[])
        if p:
            chosen={x[2]:x for x in (p[0],min(p,key=lambda x:x[1]),max(p,key=lambda x:x[1]),p[-1])}
            traces.setdefault(key,[]).extend(sorted(chosen.values(),key=lambda x:(x[0],x[2])))
    protocol=metadata(db)['protocol']
    decoder=Decoder(protocol)
    for index,r in enumerate(db.execute('SELECT id,epoch_ms,train,frequency,vals,raw FROM packets WHERE '+where+' ORDER BY epoch_ms,id',args)):
        if cancel and cancel.is_set(): raise InterruptedError('曲线计算已取消')
        if progress and index%1000==0: progress(index,count)
        if r['epoch_ms'] is None: continue
        key=(r['train'],r['frequency'])
        if fid.startswith('@'):
            v=json.loads(r['vals']).get(fid,{}).get('value')
        else:
            values,errors=decoder.decode(zlib.decompress(r['raw']),[fid])
            v=values.get(fid,{}).get('value')
            if errors: stats['field_errors']+=1
        if not isinstance(v,(int,float)) or not math.isfinite(v):
            stats['unmatched' if v is None else 'nonnumeric']+=1
            flush(key)
            if traces.get(key) and traces[key][-1] is not None: traces[key].append(None)
            continue
        stats['numeric']+=1
        pending.setdefault(key,[]).append((r['epoch_ms'],v,r['id']))
        if len(pending[key])>=bucket: flush(key)
    for key in list(pending): flush(key)
    return traces,count,bucket>1,stats


def csv_cell(value):
    if isinstance(value,str) and value[:1] in ('=','+','-','@','\t','\r'):
        return "'"+value
    return value


def export_signal_value(item):
    display=item.get('display')
    if display is not None and display!='':return display
    value=item.get('value')
    return '' if value is None else value


def export_csv(db,target,where,args,selected_ids=None,cancel=None,progress=None,mode='parsed'):
    meta=metadata(db)
    protocol=meta['protocol']
    origin = any({'source_file','source_row'} <= dict(source['columns']).keys()
                 for source in meta.get('sources',[]) if 'columns' in source)
    origin = origin and 'hdfs_source' in {row[1] for row in db.execute('PRAGMA table_info(packets)')}
    defs=signal_defs(protocol)
    defs=[f for f in defs if selected_ids is None or f['id'] in selected_ids]
    decoder=Decoder(protocol,mode)
    ids=[f['id'] for f in defs]
    rows=0
    with open(target,'w',newline='',encoding='utf-8-sig') as out:
        writer=csv.writer(out)
        writer.writerow(['序号','时间(UTC+08:00)','车辆','频率编码','载荷字节','状态','异常原因','源文件','源行号','行内包序号','源行内字节偏移','信号解析异常']+
                        (['HDFS 原始文件','HDFS 原始行号'] if origin else [])+
                        [f"{f.get('name',f['id'])} [{f['id']}] ({'原始值' if mode=='raw' else f.get('unit','')})" for f in defs])
        for r in db.execute('SELECT * FROM packets WHERE '+where+' ORDER BY epoch_ms IS NULL,epoch_ms,id',args):
            vals={}
            if cancel and cancel.is_set(): raise InterruptedError('导出已取消')
            parsed,errors=decoder.decode(zlib.decompress(r['raw']),ids)
            vals.update(parsed)
            writer.writerow([csv_cell(v) for v in [r['id'],r['time'],r['train'],r['frequency'],r['payload_length'],r['status'],r['error'],r['source'],r['row_no'],r['part'],r['byte_offset'],'; '.join(errors)]]+([csv_cell(r['hdfs_source']),r['hdfs_row']] if origin else [])+[csv_cell(export_signal_value(vals.get(i,{}))) for i in ids])
            rows+=1
            if progress and rows%1000==0: progress(rows)
    return rows


class Decoder:
    """Index 54k definitions once, instead of scanning the catalogue per packet."""
    def __init__(self,protocol,mode='parsed'):
        if mode not in ('parsed','raw'): raise ValueError('未知信号值模式')
        self.mode=mode; self.protocol=protocol
        if protocol.get('format')=='collection':
            self.collection_decoders={entry['key']:Decoder(entry['protocol'],mode) for entry in protocol['entries']}
        self.fields={f['id']:f for f in signal_defs(protocol)}
        self.groups={}
        for m in protocol.get('messages',[]):
            for f in m['signals']:
                self.groups[f['id']]=m

    def decode(self,raw,ids):
        if self.protocol.get('format')=='collection':
            from protocol_collection import select,prefix
            try:
                entry,header,packet=select(raw,self.protocol)
                head=prefix(entry)
                selected=[fid if fid.startswith('@') else fid[len(head):] for fid in ids if fid.startswith('@') or fid.startswith(head)]
                values,errors=self.collection_decoders[entry['key']].decode(raw,selected)
                return {fid if fid.startswith('@') else head+fid:value for fid,value in values.items()},errors
            except ValueError as error:return {},[str(error)]
        try:
            h=parse_protocol_header(raw,self.protocol)
        except ValueError as e:
            return {},[str(e)]
        mapping=self.protocol.get('vehicle_mapping',{}).get(h['project']+h['train'])
        protocol_id = packet_protocol_id(self.protocol, mapping)
        vals,errors={},[]
        for fid in ids:
            if fid=='@frequency':
                if self.mode=='raw' and self.protocol.get('format')=='sz6':
                    errors.append('@frequency: 深圳6号线报文无频率编码，500 ms 为协议默认值'); continue
                vals[fid]={'value':h['frequency'],'raw':h['frequency'],'offset':h.get('frequency_offset',3),'length':h.get('frequency_length',3)}; continue
            if fid=='@length':
                declared=h.get('declared_length',h['payload_length'])
                vals[fid]={'value':declared if self.mode=='raw' else h['payload_length'],'raw':declared,'offset':h.get('length_offset',{'sz3':32,'sz6':18}.get(self.protocol.get('format'),26)),'length':h.get('length_width',2)}; continue
            f=self.fields.get(fid)
            if not f: continue
            m=self.groups[fid]
            if m['frequency']!=h['frequency'] or ('protocol_id' in m and str(m['protocol_id'])!=str(protocol_id)):
                continue
            if m.get('package_order',h.get('package_order',1))!=h.get('package_order',1): continue
            if m.get('project',h['project'])!=h['project'] or m.get('train',h['train'])!=h['train']: continue
            if self.protocol.get('format')=='custom' and m.get('header_id',h.get('header_id'))!=h.get('header_id'): continue
            try:
                start=h.get('payload_start',28); end=h.get('packet_end',len(raw))-h.get('tail_length',5)
                vals[fid]=decode_field(raw[start:end],f,start,raw_only=self.mode=='raw')
            except (ValueError,IndexError,OverflowError,struct.error) as e:
                errors.append(f'{fid}: {e}')
        return vals,errors


def export_raw_bundle(db,target,where,args,cancel=None,progress=None):
    """Concatenated original packets plus an index, in original source/row order."""
    meta=metadata(db); count=offset=0; digest=hashlib.sha256()
    with tempfile.TemporaryFile(mode='w+',encoding='utf-8-sig',newline='',dir=Path(target).parent) as index:
        writer=csv.writer(index)
        writer.writerow(['报文序号','文件内偏移','字节数','时间UTC+08:00','车辆','频率','结构状态','源文件','源行号','行内包序号'])
        with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as out:
            with out.open('packets.bin','w',force_zip64=True) as binary:
                for r in db.execute('SELECT * FROM packets WHERE '+where+' ORDER BY id',args):
                    if cancel and cancel.is_set(): raise InterruptedError('原始报文导出已取消')
                    raw=zlib.decompress(r['raw']); binary.write(raw); digest.update(raw)
                    writer.writerow([csv_cell(x) for x in [r['id'],offset,len(raw),r['time'],r['train'],r['frequency'],r['status'],r['source'],r['row_no'],r['part']]])
                    offset+=len(raw); count+=1
                    if progress and count%1000==0: progress(count)
            index.seek(0)
            with out.open('index.csv','w',force_zip64=True) as entry:
                while block:=index.read(65536): entry.write(block.encode('utf-8'))
            out.writestr('manifest.json',json.dumps({'packets':count,'bytes':offset,'sha256':digest.hexdigest(),
                'protocol_sha256':meta['protocol_sha256'],'where':where,'parameters':args,
                'description':'按导入顺序逐包拼接，index.csv记录边界。包含筛选范围内结构异常的原始字节；不等同于车载设备专用文件格式。'},ensure_ascii=False,indent=2))
    return count
