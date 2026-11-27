"""Restricted translation of the observed FastParse String.format fragments.

Only arithmetic/bit operations over value and constant array indexes are accepted.
No eval/exec, method calls, imports, property access, or arbitrary Java execution.
"""
import ast
from decimal import Decimal, ROUND_HALF_UP, localcontext
from functools import lru_cache
import operator
import re
import struct

OPS={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,
     ast.RShift:operator.rshift,ast.LShift:operator.lshift,ast.BitAnd:operator.and_,
     ast.BitOr:operator.or_,ast.BitXor:operator.xor,ast.Div:operator.truediv,ast.Mod:operator.mod}


def check_node(n):
    if isinstance(n,ast.Constant) and type(n.value) in (int,float): return
    if isinstance(n,ast.Name) and n.id=='value': return
    if isinstance(n,ast.Subscript) and isinstance(n.value,ast.Name) and n.value.id=='value' and isinstance(n.slice,ast.Constant) and type(n.slice.value) is int and 0<=n.slice.value<=65535: return
    if isinstance(n,ast.UnaryOp) and isinstance(n.op,(ast.UAdd,ast.USub)):
        check_node(n.operand); return
    if isinstance(n,ast.BinOp) and type(n.op) in OPS:
        check_node(n.left); check_node(n.right)
        if isinstance(n.op,(ast.LShift,ast.RShift)) and (not isinstance(n.right,ast.Constant) or type(n.right.value) is not int or not 0<=n.right.value<=63):
            raise ValueError('位移数量必须是 0..63 的常量')
        return
    raise ValueError('不支持的脚本表达式')


def compute(n,value):
    if isinstance(n,ast.Constant): return n.value
    if isinstance(n,ast.Name): return value
    if isinstance(n,ast.Subscript): return value[n.slice.value]
    if isinstance(n,ast.UnaryOp):
        v=compute(n.operand,value)
        return -v if isinstance(n.op,ast.USub) else v
    a,b=compute(n.left,value),compute(n.right,value)
    if isinstance(n.op,ast.Div) and isinstance(a,int) and isinstance(b,int):
        if b==0: raise ValueError('除数为零')
        return (-1 if (a<0)!=(b<0) else 1)*(abs(a)//abs(b))
    if isinstance(n.op,ast.Mod) and isinstance(a,int) and isinstance(b,int):
        if b==0: raise ValueError('除数为零')
        q=(-1 if (a<0)!=(b<0) else 1)*(abs(a)//abs(b))
        return a-q*b
    return OPS[type(n.op)](a,b)


@lru_cache(maxsize=512)
def compile_transform(script):
    text=script.strip()
    if not text: return None
    if re.fullmatch(r'result\s*=\s*String\.valueOf\(Float\.intBitsToFloat\(\(int\)\s*value\)\)\s*;',text):
        return ('float_bits',None,None)
    normalized=text.replace('\\r',' ').replace('\\n',' ')
    loop=re.fullmatch(r'for\s*\(int i\s*=\s*0;\s*i\s*<\s*value\.length;\s*i\s*\+\+\)\s*\{\s*if\s*\(value\[i\]\s*<\s*0\)\s*\{\s*value\[i\]\s*=\s*0;\s*\}\s*\}\s*(result\s*=\s*String\.format\(.*\);)',normalized,re.S)
    clamp=False
    if loop: text=loop.group(1); clamp=True
    valueof=re.fullmatch(r'result\s*=\s*String\.valueOf\((.*?)\)\s*;',text,re.S)
    if valueof:
        node=ast.parse(valueof.group(1),mode='eval').body; check_node(node)
        return ('valueof',None,[node])
    if re.fullmatch(r'result\s*=\s*String\.format\("%d\.%d\.%s",\s*\(value\s*>>\s*12\)\s*&\s*0x0F,\s*value\s*>>\s*8\s*&\s*0x0F,\s*\(value\s*&\s*0xFF\)\s*<\s*10\s*\?\s*"0"\s*\+\s*\(value\s*&\s*0xFF\)\s*:\s*\(value\s*&\s*0xFF\)\);',text): return ('version3',None,None)
    if re.fullmatch(r'result\s*=\s*String\.format\("%s\.%s",\s*\(value\s*>>\s*8\)\s*&\s*255,\s*\(value\s*&\s*255\)\s*<\s*10\s*\?\s*"0"\s*\+\s*\(value\s*&\s*255\)\s*:\s*\(value\s*&\s*255\)\);',text): return ('version2',None,None)
    m=re.fullmatch(r'result\s*=\s*String\.format\("([%\w.\-]+)",\s*(.*?)\)\s*;',text)
    if not m: raise ValueError('脚本不在已验证的本地转换范围内')
    fmt,expr=m.groups()
    tokens=re.findall(r'%(?:0?\d+)?(?:\.\d+)?[df]',fmt)
    if re.sub(r'%(?:0?\d+)?(?:\.\d+)?[df]','',fmt).strip('V.D-_0123456789'):
        raise ValueError('格式串不受支持')
    tree=ast.parse('('+expr+',)',mode='eval').body
    if not isinstance(tree,ast.Tuple) or len(tree.elts)!=len(tokens):
        raise ValueError('脚本参数数量与格式串不匹配')
    for node in tree.elts: check_node(node)
    return ('clamp_format' if clamp else 'format',fmt,tree.elts)


def transform(script,value):
    spec=compile_transform(script)
    if spec is None: return value,str(value)
    if spec[0]=='float_bits':
        v=struct.unpack('>f',int(value & 0xffffffff).to_bytes(4,'big'))[0]
        return v,str(v)
    if spec[0]=='version3':
        text=f'{(value>>12)&15}.{(value>>8)&15}.{value&255:02d}'
        return text,text
    if spec[0]=='version2':
        text=f'{(value>>8)&255}.{value&255:02d}'
        return text,text
    if spec[0]=='valueof':
        v=compute(spec[2][0],value); return v,str(v)
    _,fmt,nodes=spec
    if spec[0]=='clamp_format': value=[max(0,v) for v in value]
    args=iter(compute(n,value) for n in nodes)
    def replace(m):
        v=next(args)
        if m.group().endswith('d'):
            if not isinstance(v,int): raise ValueError('Java %d 输入不是整数')
            return m.group()%v
        precision=int(re.search(r'\.(\d+)',m.group()).group(1)) if '.' in m.group() else 6
        with localcontext() as ctx:
            ctx.prec=60
            d=Decimal(str(v)).quantize(Decimal(1).scaleb(-precision),rounding=ROUND_HALF_UP)
            return format(d,f'.{precision}f')
    display=re.sub(r'%(?:0?\d+)?(?:\.\d+)?[df]',replace,fmt)
    # Multi-component version strings are deliberately not coerced into trend values.
    if len(nodes)==1 and re.fullmatch(r'[-+]?\d+(?:\.\d+)?',display):
        return float(display) if '.' in display else int(display),display
    return display,display
