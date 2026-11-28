"""Per-record selection of explicit protocol snapshots, rejecting ambiguous versions."""
from copy import deepcopy
import hashlib


def prefix(entry): return hashlib.sha256(entry['key'].encode()).hexdigest()[:16]+'::'


def build(entries):
    import core
    entries=deepcopy(entries)
    result=dict(format='collection',name='多协议联合分析',version='快照组合',timezone='+08:00',entries=entries,messages=[])
    for entry in entries:
        core.validate_protocol(entry['protocol'])
        for group in entry['protocol'].get('messages',[]):
            group=deepcopy(group)
            for signal in group['signals']:
                signal['id']=prefix(entry)+signal['id']
                signal['name']=entry['protocol'].get('name','')+' / '+entry['protocol'].get('version','')+' · '+signal.get('name',signal['id'])
            result['messages'].append(group)
    return result


def validate(protocol):
    import core
    entries=protocol.get('entries')
    if not isinstance(entries,list) or not 1<=len(entries)<=100: raise ValueError('联合分析须包含 1～100 个协议快照')
    keys=set()
    for entry in entries:
        if entry['key'] in keys or entry['protocol'].get('format')=='collection': raise ValueError('联合分析包含重复或嵌套协议')
        keys.add(entry['key']);core.validate_protocol(entry['protocol'])
    if build(entries)['messages']!=protocol.get('messages'): raise ValueError('联合分析信号目录与协议快照不一致')


def matches(header,protocol):
    groups=protocol.get('messages',[])
    if not groups:return True
    mapping=protocol.get('vehicle_mapping',{}).get(header['project']+header['train'],{})
    return any(group['frequency']==header['frequency'] and
        ('protocol_id' not in group or str(group['protocol_id'])==str(mapping.get('protocol_id'))) and
        group.get('package_order',header.get('package_order',1))==header.get('package_order',1) and
        group.get('project',header['project'])==header['project'] and group.get('train',header['train'])==header['train']
        for group in groups)


def select(raw,protocol,split=False):
    import core
    found=[]
    for entry in protocol['entries']:
        try:
            packet=raw
            if split:
                offset,packet,error=next(iter(core.split_protocol_packets(raw,entry['protocol'])))
                if error:continue
            header=core.parse_protocol_header(packet,entry['protocol'])
            if matches(header,entry['protocol']):found.append((entry,header,packet))
        except (ValueError,IndexError,OverflowError,StopIteration):continue
    if len(found)>1:raise ValueError('多个协议或版本同时匹配，无法确定；请缩小版本选择或补充车辆、报文组适用条件')
    if not found:raise ValueError('当前报文未匹配所选协议头、协议编号或适用条件')
    return found[0]


def split(raw,protocol):
    position=0
    if not raw:yield 0,b'','空报文';return
    while position<len(raw):
        try:entry,header,packet=select(raw[position:],protocol,True)
        except ValueError as error:yield position,raw[position:],str(error);return
        yield position,packet,''
        position+=len(packet)


def decode(raw,protocol,ids=None):
    import core
    entry,header,packet=select(raw,protocol)
    head=prefix(entry)
    selected=None if ids is None else {fid[len(head):] for fid in ids if fid.startswith(head)}
    h,values,status,error=core.decode_packet(raw,entry['protocol'],selected)
    h['_vehicle_mapping']=entry['protocol'].get('vehicle_mapping',{})
    return h,{fid if fid.startswith('@') else head+fid:value for fid,value in values.items()},status,error
