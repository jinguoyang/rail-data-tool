"""Convert the read-only database snapshot into a portable local protocol."""
import json
from pathlib import Path
import sys
from collections import defaultdict,Counter
from transforms import compile_transform
from core import validate_protocol

def convert(snapshot):
    groups=defaultdict(list)
    unsupported=[]
    types={'BOOLEAN1':'bool','INTEGER8':'s8','INTEGERS8':'s8','INTEGER16':'s16','INTEGERS16':'s16',
           'INTEGER32':'s32','UNSIGNED8':'u8','UNSIGNEDS8':'u8','UNSIGNED16':'u16',
           'UNSIGNEDS16':'u16','UNSIGNED32':'u32','UNSIGNEDS32':'u32'}
    for s in snapshot['signals']:
        dtype=s['data_type'].replace(' ','')
        f={'id':str(s['id']),'name':s['name_cn'] or s['name_en'] or str(s['id']),
           'name_en':s['name_en'] or '', 'unit':s['unit'] or '', 'location':s['location'] or '',
           'byte_offset':s['byte_offset'],'bit_offset':s['bit_offset'] or 0,
           'type':types.get(dtype,'unsupported'),'endian':'big','source_type':dtype}
        if dtype.lower().startswith('byte') and dtype[4:].isdigit():
            f.update(type='bytes',length=int(dtype[4:]))
        if dtype in ('BOOLEAN2','UNSIGNED10'):
            f.update(type='bits_msb',bit_length=2 if dtype=='BOOLEAN2' else 10)
        script=(s['parse_script'] or '').strip()
        if script:
            compile_transform(script)
            f['transform_script']=script
        if f['type']=='unsupported': unsupported.append(f['id'])
        groups[(str(s['protocol_id']),s['frames_type'],s['package_order'])].append(f)
    messages=[]
    for (pid,freq,order),signals in sorted(groups.items()):
        if order!=1: raise ValueError(f'尚未支持的包序号 {order}')
        messages.append({'protocol_id':pid,'frequency':freq,'package_order':order,'signals':signals})
    mappings={}
    for project,raw_train,vehicle,pid in snapshot['mappings']:
        key=project+raw_train
        val={'protocol_id':str(pid),'vehicle_code':vehicle}
        if key in mappings and mappings[key]!=val: raise ValueError('车辆协议映射不唯一：'+key)
        mappings[key]=val
    protocol={'format':'sz12','name':'深圳12号线 · 数据库协议快照','version':'2026-10-29',
              'timezone':'+08:00','source_table':'comm_original_signal',
              'notes':'按 FastParse 的载荷偏移、大端及位序转换。字段异常保留原因，不填零。校验码算法待确认。',
              'vehicle_mapping':mappings,'messages':messages,'unsupported_signal_ids':unsupported}
    return validate_protocol(protocol)

if __name__=='__main__':
    p=convert(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')))
    Path(sys.argv[2]).parent.mkdir(parents=True,exist_ok=True)
    Path(sys.argv[2]).write_text(json.dumps(p,ensure_ascii=False,indent=2),encoding='utf-8')
    print('signals',sum(len(m['signals']) for m in p['messages']),'unsupported',p['unsupported_signal_ids'])
