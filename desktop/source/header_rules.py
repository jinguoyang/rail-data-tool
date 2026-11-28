"""Lossless editable download-header rules and sample validation."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import hashlib
import json
import re

FIELDS=('vehicle','time','millis','type','order')
ENCODINGS={'constant':0,'ascii':None,'asciiMap':None,'u8':1,'i8':1,'u8x100':1,
           'u16be':2,'u16le':2,'i16be':2,'split100':2,'decimalPair':2,
           'u24be':3,'u32be':4,'u32le':4,'i32be':4,'i64be':8,'i64le':8}
LEGACY_ENCODINGS=frozenset(ENCODINGS)

for _signed in ('u','i'):
    for _bits in (16,24,32,64):
        for _endian in ('be','le'): ENCODINGS[_signed+str(_bits)+_endian]=_bits//8

LABELS={'vehicle':'车号','time':'时间','millis':'毫秒','type':'报文类型','order':'包序号'}
DEFAULTS=dict(marker='',minimumLength=1,minimumVehicleLength=1,timeKind='epochSeconds',adjustmentSeconds=0)


def integer(value,label,minimum,maximum):
    if type(value) is not int or not minimum<=value<=maximum:
        raise ValueError(f'{label}须为 {minimum}～{maximum} 的整数')
    return value


def validate_rule(rule):
    if not isinstance(rule,dict): raise ValueError('协议头字段规则必须为对象')
    unknown=set(rule)-set(DEFAULTS)-set(FIELDS)
    if unknown: raise ValueError('不支持的规则属性：'+', '.join(sorted(unknown)))
    marker=rule.get('marker','')
    if not isinstance(marker,str) or not re.fullmatch(r'(?:[0-9a-fA-F]{2})*',re.sub(r'\s+','',marker)) or len(bytes.fromhex(marker))>32:
        raise ValueError('起始标志须为最多 32 字节的十六进制，可为空')
    integer(rule.get('adjustmentSeconds',0),'时间修正',-86400,86400)
    kind=rule.get('timeKind','epochSeconds')
    if kind not in ('calendar','epochSeconds','epochMillis'): raise ValueError('时间表示无效')
    required=max(1,len(bytes.fromhex(marker)))
    for key in FIELDS:
        field=rule.get(key)
        if key=='millis' and (field is None or kind=='epochMillis'): continue
        if not isinstance(field,dict): raise ValueError(LABELS[key]+'不能为空')
        if set(field)-{'encoding','offset','length','value','mapping'}: raise ValueError(LABELS[key]+'包含未知属性')
        encoding=field.get('encoding')
        if encoding not in ENCODINGS: raise ValueError(LABELS[key]+'编码无效')
        width=6 if key=='time' and kind=='calendar' else ENCODINGS[encoding]
        if width is None:
            width=integer(field.get('length'),'字段长度',1,32)
        offset=integer(field.get('offset',0),'字节偏移',0,65536-width)
        if encoding=='constant' and key in ('vehicle','time'): raise ValueError(LABELS[key]+'不支持固定值')
        if encoding=='ascii' and key!='vehicle': raise ValueError('只有车号字段允许直接使用 ASCII')
        if encoding=='asciiMap':
            mapping=field.get('mapping')
            if not isinstance(mapping,dict) or not 1<=len(mapping)<=100: raise ValueError('ASCII 映射须包含 1～100 项')
            for raw,value in mapping.items():
                if not isinstance(raw,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',raw) or len(raw)>field.get('length',0): raise ValueError('ASCII 映射原始值无效')
                integer(value,'ASCII 映射值',0,0xffffff)
        if encoding=='constant': integer(field.get('value',0),LABELS[key]+'常量',0,{'millis':999,'type':0xffffff,'order':65535}[key])
        if width: required=max(required,offset+width)
    return required


def canonical(rule):
    validate_rule(rule)
    result={**DEFAULTS,**deepcopy(rule)}
    result['minimumLength']=validate_rule(rule)
    result['minimumVehicleLength']=1
    result['marker']=bytes.fromhex(result['marker']).hex().upper()
    result.setdefault('millis',None)
    for key in FIELDS:
        if result[key] is not None:
            result[key].setdefault('offset',0)
            if result[key]['encoding']=='constant': result[key].setdefault('value',0)
    return result


def fingerprint(rule):
    return hashlib.sha256(json.dumps(canonical(rule),sort_keys=True,separators=(',',':')).encode()).hexdigest()


def decode_field(raw,field):
    encoding=field['encoding'];offset=field.get('offset',0)
    if encoding=='constant': return field.get('value',0)
    if encoding in ('ascii','asciiMap'):
        value=raw[offset:offset+field['length']].decode('ascii').strip(''.join(chr(value) for value in range(33)))
        if encoding=='ascii': return value
        if value not in field['mapping']: raise ValueError('报文值不在 ASCII 映射中')
        return field['mapping'][value]
    if encoding=='u8x100': return raw[offset]*100
    if encoding=='split100': return raw[offset]*100+raw[offset+1]
    if encoding=='decimalPair':
        signed=lambda byte:byte if byte<128 else byte-256
        return int(str(signed(raw[offset]))+str(signed(raw[offset+1])))
    value=int.from_bytes(raw[offset:offset+ENCODINGS[encoding]],'little' if encoding.endswith('le') else 'big',signed=encoding.startswith('i'))
    if encoding.startswith('u64') and value>2**63-1: raise ValueError('无符号 64 位值超出可处理范围')
    return value


def parse_sample(rule,raw):
    required=validate_rule(rule)
    if len(raw)<required: raise ValueError(f'报文长度不足 {required} 字节，实际 {len(raw)}')
    if not raw.startswith(bytes.fromhex(rule.get('marker',''))): raise ValueError('起始标志不匹配')
    vehicle=decode_field(raw,rule['vehicle'])
    if isinstance(vehicle,int) and vehicle<0: raise ValueError('车辆编号无效')
    vehicle=str(vehicle)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',vehicle): raise ValueError('车辆编号无效')
    kind=rule.get('timeKind','epochSeconds')
    millis=0 if rule.get('millis') is None or kind=='epochMillis' else decode_field(raw,rule['millis'])
    if not 0<=millis<=999: raise ValueError('毫秒超出 0～999')
    if kind=='calendar':
        offset=rule['time'].get('offset',0)
        parts=raw[offset:offset+6]
        value=datetime(2000+parts[0],*parts[1:],tzinfo=timezone(timedelta(hours=8)))
        timestamp=round(value.timestamp()*1000)
    else:
        timestamp=decode_field(raw,rule['time'])*(1000 if kind=='epochSeconds' else 1)
    timestamp+=rule.get('adjustmentSeconds',0)*1000+millis
    typ=decode_field(raw,rule['type']);order=decode_field(raw,rule['order'])
    integer(typ,'报文类型',0,0xffffff);integer(order,'包序号',0,65535)
    return dict(vehicle=vehicle,epoch_ms=timestamp,time=datetime.fromtimestamp(timestamp/1000,timezone(timedelta(hours=8))).isoformat(timespec='milliseconds'),type=typ,order=order)


class RuleModel:
    def __init__(self,rule): self.rule=deepcopy(rule)
    def rows(self):
        validate_rule(self.rule)
        return {key:deepcopy(self.rule.get(key)) for key in FIELDS}
    def export(self,globals=None,rows=None):
        result=deepcopy(self.rule)
        if globals:
            for key,value in globals.items():
                if key in result or value!=DEFAULTS.get(key): result[key]=value
        if rows is not None:
            for key,value in rows.items():
                if value is None and key not in result: continue
                result[key]=deepcopy(value)
        validate_rule(result)
        return result


def definition_fingerprint(header):
    from packet_layout import validate_layout
    value=dict(rule=canonical(header['rule']))
    if header.get('layout') is not None:
        layout=deepcopy(validate_layout(header['layout']))
        layout['tailMarker']=bytes.fromhex(layout.get('tailMarker','')).hex().upper()
        layout.setdefault('lengthAdjustment',0)
        if layout.get('length') is None:layout.pop('lengthKind',None)
        value['layout']=layout
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def simplify_rule(rule):
    result=deepcopy(rule)
    result['minimumVehicleLength']=1  # Compatibility with older Agent transports.
    result['minimumLength']=validate_rule(result)
    return result


def requires_new_integer_codec(rule):
    return any(field and field.get('encoding') not in LEGACY_ENCODINGS for field in (rule.get(key) for key in FIELDS))
