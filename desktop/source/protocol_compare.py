"""Compare protocol groups using their complete signal definitions."""
import json


def _index(protocol, group):
    result={}
    for m in protocol.get('messages',[]):
        if (str(m.get('protocol_id','')),m['frequency'])!=group:continue
        order=m.get('package_order',1)
        for field in m.get('signals',[]):
            key=(str(m.get('protocol_id','')),m['frequency'],str(order),str(field['id']))
            if key in result:raise ValueError(f'协议中存在重复的信号标识：{key}，无法可靠对比')
            result[key]=field
    return result


def compare(old,new,old_group,new_group):
    a=_index(old,old_group);b=_index(new,new_group);out=[]
    for key in sorted(a.keys()|b.keys()):
        x=a.get(key);y=b.get(key)
        if x is None:out.append((key,'新增',{},y))
        elif y is None:out.append((key,'删除',x,{}))
        else:
            changes={k:(x.get(k),y.get(k)) for k in sorted(x.keys()|y.keys()) if x.get(k)!=y.get(k) or (k in x)!=(k in y)}
            if changes:out.append((key,'修改',x,y))
    return out


def describe(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
