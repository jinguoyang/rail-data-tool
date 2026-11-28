"""Explicit framing for user-defined protocol heads; no guessed payload offsets."""
from copy import deepcopy
from header_rules import validate_rule,parse_sample,decode_field,ENCODINGS


def validate_layout(layout):
    if not isinstance(layout,dict): raise ValueError('请填写报文结构')
    if set(layout)-{'payloadStart','tailLength','tailMarker','length','lengthKind','lengthAdjustment','project','frequency'}: raise ValueError('报文结构包含不支持的属性')
    if not isinstance(layout.get('tailMarker',''),str): raise ValueError('包尾标志须为十六进制文字')
    for key in ('payloadStart','tailLength'):
        if type(layout.get(key)) is not int or not 0<=layout[key]<=65536: raise ValueError('载荷起点和包尾长度须为 0～65536')
    tail=bytes.fromhex(layout.get('tailMarker',''))
    if len(tail)>layout['tailLength']: raise ValueError('包尾标志长于包尾区域')
    field=layout.get('length')
    if field is not None:
        if not isinstance(field,dict) or set(field)-{'offset','encoding'}: raise ValueError('长度字段结构无效')
        if field.get('encoding') not in ('u8','u16be','u16le','u24be','u24le','u32be','u32le'): raise ValueError('长度字段编码无效')
        if type(field.get('offset')) is not int or not 0<=field['offset']<=65532: raise ValueError('长度字段偏移无效')
        if layout.get('lengthKind') not in ('payload','packet'): raise ValueError('长度含义无效')
        if field['offset']+ENCODINGS[field['encoding']]>layout['payloadStart']: raise ValueError('长度字段必须位于载荷起点之前')
    if type(layout.get('lengthAdjustment',0)) is not int: raise ValueError('长度修正须为整数')
    project=layout.get('project')
    if project is not None and (not isinstance(project,dict) or set(project)-{'encoding','offset','length'}): raise ValueError('项目编码字段结构无效')
    if project and (project.get('encoding')!='ascii' or type(project.get('offset')) is not int or project['offset']<0 or type(project.get('length')) is not int or not 1<=project['length']<=32): raise ValueError('项目编码须为有效 ASCII 字段')
    if project and project['offset']+project['length']>layout['payloadStart']: raise ValueError('项目编码越过载荷起点')
    frequency=layout.get('frequency')
    if frequency is not None:
        if not isinstance(frequency,dict) or set(frequency)-{'encoding','offset','value'} or frequency.get('encoding') not in ('constant','u8','u16be','u16le','u24be','u24le','u32be','u32le'): raise ValueError('周期编码字段无效')
        if frequency['encoding']=='constant':
            if type(frequency.get('value')) is not int or not 0<=frequency['value']<=0xffffff: raise ValueError('周期编码常量无效')
        elif type(frequency.get('offset')) is not int or not 0<=frequency['offset']<=layout['payloadStart']-ENCODINGS[frequency['encoding']]: raise ValueError('周期编码字段越过载荷起点')
    return layout


def definitions(protocol):
    items=protocol.get('headerDefinitions')
    if not isinstance(items,list) or not items: raise ValueError('自定义协议缺少协议头快照')
    seen=set()
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get('id'),str) or not item['id'] or item['id'] in seen: raise ValueError('协议头快照标识缺失或重复')
        seen.add(item['id'])
        validate_rule(item['rule']);validate_layout(item['layout'])
    return items


def packet_size(raw,item):
    layout=item['layout'];field=layout.get('length')
    if field:
        width=ENCODINGS[field['encoding']]
        if len(raw)<field['offset']+width: raise ValueError('长度字段被截断')
        declared=decode_field(raw,field)
        size=declared+layout.get('lengthAdjustment',0)
        if layout['lengthKind']=='payload': size+=layout['payloadStart']+layout['tailLength']
    else: size=len(raw)
    if size<layout['payloadStart']+layout['tailLength'] or size<=0: raise ValueError('报文长度无效')
    return size


def parse(raw,item):
    rule=item['rule'];layout=item['layout'];header=parse_sample(rule,raw)
    size=packet_size(raw,item)
    if len(raw)!=size: raise ValueError(f'报文长度不符，应为 {size} 字节，实际 {len(raw)}')
    marker=bytes.fromhex(layout.get('tailMarker',''))
    if marker and not raw.endswith(marker): raise ValueError('包尾标志不匹配')
    project=decode_field(raw,layout['project']) if layout.get('project') else ''
    frequency=layout.get('frequency') or rule['type']
    length=layout.get('length') or {}
    frequency_value=decode_field(raw,frequency)
    if not 0<=frequency_value<=0xffffff:raise ValueError('周期编码超出范围')
    return dict(time=header['time'].replace('T',' ')[:23],epoch_ms=header['epoch_ms'],project=project,train=header['vehicle'],
                frequency=frequency_value,package_order=header['order'],payload_start=layout['payloadStart'],
                payload_length=size-layout['payloadStart']-layout['tailLength'],packet_end=size,tail_length=layout['tailLength'],
                header_id=item['id'],frequency_offset=frequency.get('offset',0),frequency_length=ENCODINGS.get(frequency['encoding']) or frequency.get('length',0),
                declared_length=decode_field(raw,length) if length else size-layout['payloadStart']-layout['tailLength'],
                length_offset=length.get('offset',0),length_width=ENCODINGS.get(length.get('encoding'),0))


def select(raw,items):
    matches=[];errors=[]
    for item in items:
        try:
            size=packet_size(raw,item)
            matches.append((item,size,parse(raw[:size],item)))
        except (ValueError,OverflowError,IndexError) as error: errors.append(str(error))
    if len(matches)>1: raise ValueError('多个协议头同时匹配，无法确定报文结构')
    if not matches: raise ValueError('未匹配协议头：'+'；'.join(errors[:3]))
    return matches[0]


def split(raw,protocol):
    items=definitions(protocol);offset=0
    if not raw: yield 0,b'','空报文';return
    while offset<len(raw):
        try: item,size,header=select(raw[offset:],items)
        except (ValueError,OverflowError) as error:
            yield offset,raw[offset:],str(error);return
        yield offset,raw[offset:offset+size],''
        offset+=size


def parse_protocol(raw,protocol):
    item,size,header=select(raw,definitions(protocol))
    if size!=len(raw): raise ValueError('当前记录包含多个报文，请先拆包')
    return header
