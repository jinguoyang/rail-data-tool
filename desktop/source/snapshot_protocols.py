"""Read-only protocol snapshot generator. Credentials via PG* environment variables."""
import argparse,json
from collections import defaultdict
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from transforms import compile_transform
import core

LINES=[('深圳12号线','phm-shenzhen12-develop','comm_original_signal','sz12'),('深圳3号线','phm-shenzhen3-develop','comm_original_signal','sz3'),('深圳6号线','phm-shenzhen6-develop','comm_original_signal_new','sz6'),('深圳6号线支线','phm-shenzhen6-branch-develop','comm_original_signal','sz6b')]
TYPES={'BOOLEAN1':'bool','INTEGER8':'s8','INTEGERS8':'s8','INTEGER16':'s16','INTEGERS16':'s16','INTEGER32':'s32','UNSIGNED8':'u8','UNSIGNEDS8':'u8','UNSIGNED16':'u16','UNSIGNEDS16':'u16','UNSIGNED32':'u32','UNSIGNEDS32':'u32'}

def snapshot(db,table,name,fmt):
    with psycopg.connect(dbname=db,connect_timeout=5,row_factory=dict_row,options='-c default_transaction_read_only=on') as conn:
        with conn.cursor() as cur:
            extras='50 as frames_type, 0 as package_order' if fmt=='sz6' else 'frames_type,package_order'
            cur.execute(f'select id,protocol_id,name_cn,name_en,byte_offset,bit_offset,data_type,unit,location,subsystem,remark,parse_script,{extras} from {table}')
            rows=cur.fetchall()
            cur.execute('select ml.project_asc_code,mv.vehicle_asc_code,mv.vehicle_code,cvtp.protocol_id from mtr_vehicle mv join mtr_line ml on ml.id=mv.metro_line_id join comm_vehicle_tcp_protocol cvtp on cvtp.vehicle_id=mv.id where cvtp.valid=1 and mv.del_flag=0')
            vehicles=cur.fetchall()
    groups=defaultdict(list); unsupported=[]
    for row in rows:
        dtype=row['data_type'].replace(' ','');fid=str(row['id']);original_dtype=dtype
        if fmt=='sz12' and fid=='76908' and dtype=='LCUWOSB_5': dtype='BOOLEAN1'
        f={'id':fid,'name':row['name_cn'] or row['name_en'] or fid,'name_en':row['name_en'] or '', 'unit':row['unit'] or '', 'location':str(row['location'] or ''), 'subsystem':str(row['subsystem'] or ''), 'remark':row['remark'] or '', 'byte_offset':row['byte_offset'],'bit_offset':row['bit_offset'] or 0,'type':TYPES.get(dtype,'unsupported'),'source_type':dtype,'endian':'big'}
        if dtype!=original_dtype:
            f['original_data_type']=original_dtype;f['type_correction']='用户确认按 BOOLEAN1 解析'
        if dtype.lower().startswith('byte') and dtype[4:].isdigit(): f.update(type='bytes',length=int(dtype[4:]))
        if dtype in ('BOOLEAN2','UNSIGNED10'):f.update(type='bits_msb',bit_length=2 if dtype=='BOOLEAN2' else 10)
        script=(row['parse_script'] or '').strip()
        if fmt=='sz3' and fid in {'35667','35668','35669','35670'} and script=='String.format("%.2f", value * 0.025 );':
            f['original_script']=script; f['script_correction']='用户确认原值乘以0.025并保留两位小数'; script='result = String.format("%.2f", value * 0.025 );'
        if script:
            try:compile_transform(script);f['transform_script']=script
            except Exception:f['unavailable_script']=script;unsupported.append(fid)
        if f['type']=='unsupported':unsupported.append(fid)
        if row['frames_type'] is None or row['package_order'] is None: raise ValueError(f'{db}: signal {fid} missing frequency or package order')
        groups[(str(row['protocol_id']),int(row['frames_type']),int(row['package_order']))].append(f)
    mapping={}
    for v in vehicles:
        if any(v.get(x) is None for x in ('project_asc_code','vehicle_asc_code','vehicle_code','protocol_id')):continue
        k=v['project_asc_code'].strip()+v['vehicle_asc_code'].strip(); value={'protocol_id':str(v['protocol_id']),'vehicle_code':v['vehicle_code']}
        if k in mapping and mapping[k]!=value:raise ValueError(f'{db}: ambiguous vehicle mapping {k}')
        mapping[k]=value
    p={'format':fmt,'name':name,'version':'数据库快照-2026-10-30','timezone':'+08:00','source_table':table,'vehicle_mapping':mapping,'messages':[{'protocol_id':pid,'frequency':freq,'package_order':order,'signals':fs} for (pid,freq,order),fs in sorted(groups.items())], 'unsupported_signal_ids':sorted(set(unsupported))}
    return core.validate_protocol(p)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('out',type=Path);args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    for name,db,table,fmt in LINES:
        p=snapshot(db,table,name,fmt)
        target=args.out/(name+'.json');tmp=target.with_suffix('.tmp')
        tmp.write_text(json.dumps(p,ensure_ascii=False,separators=(',',':')),encoding='utf-8');tmp.replace(target)
        print(name,len(p['vehicle_mapping']),sum(len(x['signals']) for x in p['messages']),'unavailable',len(p['unsupported_signal_ids']))
