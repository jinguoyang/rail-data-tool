"""Portable, protocol-bound sets of user-selected signal IDs."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import uuid
import unicodedata


def protocol_digest(protocol):
    encoded=json.dumps(protocol,ensure_ascii=False,sort_keys=True).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


class PresetStore:
    def __init__(self,directory): self.directory=Path(directory)
    def path(self,key):
        if not re.fullmatch(r'[0-9a-f]{32}',str(key)):raise ValueError('组合标识无效')
        return self.directory/(key+'.json')
    def read(self,key):
        data=json.loads(self.path(key).read_text('utf-8-sig'))
        return self.validate(data)
    @staticmethod
    def validate(data):
        if data.get('format')!='rail-signal-preset-1' or not isinstance(data.get('ids'),list) or not all(isinstance(x,str) and x for x in data['ids']):raise ValueError('组合文件格式无效')
        if not 1<=len(data['ids'])<=32 or len(set(data['ids']))!=len(data['ids']):raise ValueError('组合信号数量或重复项无效')
        if not isinstance(data.get('name'),str) or not data['name'].strip() or not re.fullmatch(r'[0-9a-f]{64}',str(data.get('protocol_sha256',''))):raise ValueError('组合文件缺少名称或协议标识')
        return data
    def listing(self):
        items=[];errors=[]
        for path in sorted(self.directory.glob('*.json')):
            try:items.append((path.stem,self.read(path.stem)))
            except Exception as e:errors.append(f'{path.name}: {e}')
        return sorted(items,key=lambda x:(x[1]['name'].casefold(),x[0])),errors
    def save(self,name,protocol,ids,key=None):
        name=str(name).strip()
        if not name or len(name)>80 or '\n' in name or '\r' in name:raise ValueError('组合名称需为 1 至 80 个字符且不能换行')
        ids=list(ids)
        if not ids or len(ids)>32 or len(set(ids))!=len(ids) or not all(isinstance(x,str) and x for x in ids):raise ValueError('请选择 1 至 32 个不同信号')
        digest=protocol_digest(protocol);items,errors=self.listing()
        if errors:raise ValueError('存在无法读取的组合文件，请先检查：'+errors[0])
        if any(k!=key and unicodedata.normalize('NFKC',data['name'].strip()).casefold()==unicodedata.normalize('NFKC',name).casefold() and data['protocol_sha256']==digest for k,data in items):raise ValueError('当前协议下组合名称重复，请换名或更新已有组合')
        if key is not None:
            old=self.read(key)
            if old['protocol_sha256']!=digest:raise ValueError('组合与当前协议不同，不能覆盖；请另存新组合')
        else:key=uuid.uuid4().hex
        data={'format':'rail-signal-preset-1','name':name,'protocol_sha256':digest,'protocol_name':protocol.get('name',''),'protocol_version':protocol.get('version',''),'ids':ids}
        self.write(key,data)
        return key
    def write(self,key,data):
        self.directory.mkdir(parents=True,exist_ok=True);fd,temp=tempfile.mkstemp(prefix='.preset-',suffix='.tmp',dir=self.directory)
        try:
            with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as f:json.dump(data,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
            os.replace(temp,self.path(key))
        finally:
            if os.path.exists(temp):os.unlink(temp)
    def delete(self,key): self.path(key).unlink()


def resolve(preset,protocol,fields):
    if preset['protocol_sha256']!=protocol_digest(protocol):raise ValueError('组合所属协议与当前分析的协议快照不同，请选择匹配的分析或重新保存组合')
    missing=[x for x in preset['ids'] if x not in fields]
    if missing:raise ValueError('组合中的信号不存在：'+', '.join(missing[:8]))
    if len(preset['ids'])>32:raise ValueError('组合超过 32 个信号，请重新配置')
    return list(preset['ids'])
