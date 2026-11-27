"""Independent Java byte and String.format reference, using actual source scripts."""
import json
from pathlib import Path
import subprocess
import sys
import zlib
import math
import core

ROOT=Path(__file__).resolve().parent.parent/'java_reference'
ROOT.mkdir(exist_ok=True)
protocol=core.load_protocol(sys.argv[1])
defs=[f for m in protocol['messages'] for f in m['signals']]
scripts={}
for f in defs:
    script=f.get('transform_script','')
    if script:
        key=(script,f['type']=='bytes')
        if key not in scripts: scripts[key]=len(scripts)
methods=[]
for (script,isbytes),i in scripts.items():
    methods.append(f'static String f{i}('+('byte[]' if isbytes else 'long')+' value) {String result; '+script+' return result;}')
switch='\n'.join(f'case {i}: return f{i}('+('arr' if isbytes else 'value')+');' for (script,isbytes),i in scripts.items())
java=r'''
import java.nio.*; import java.nio.file.*; import java.nio.charset.*; import java.util.*;
public class Reference {
METHODS
static String converted(int id,long value,byte[] arr) {switch(id) {SWITCH default:return String.valueOf(value);}}
public static void main(String[] args)throws Exception {
 Locale.setDefault(Locale.US);
 byte[] raw=Files.readAllBytes(Paths.get(args[0]));
 for(String line:Files.readAllLines(Paths.get(args[1]),StandardCharsets.UTF_8)) {
  String[] f=line.split("\t",-1);String id=f[0],type=f[1];int off=Integer.parseInt(f[2])+28,bit=Integer.parseInt(f[3]),len=Integer.parseInt(f[4]),script=Integer.parseInt(f[5]);
  try {
   if(off+len>raw.length-5)throw new Exception("bounds");
   long value=0;byte[] arr=Arrays.copyOfRange(raw,off,off+len);
   switch(type) {
    case "bool":value=(raw[off]>>bit)&1;break;
    case "s8":value=raw[off];break;
    case "u8":value=raw[off]&255;break;
    case "s16":value=ByteBuffer.wrap(arr).getShort();break;
    case "u16":value=ByteBuffer.wrap(arr).getShort()&65535;break;
    case "s32":value=ByteBuffer.wrap(arr).getInt();break;
    case "u32":value=ByteBuffer.wrap(arr).getInt()&0xffffffffL;break;
    case "bytes":break;
    default:throw new Exception("unsupported");
   }
   System.out.println(id+"\t"+converted(script,value,arr));
  } catch(Exception e) {System.out.println(id+"\t!ERROR:"+e.getMessage());}
 }
}
}
'''.replace('METHODS','\n'.join(methods)).replace('SWITCH',switch)
(ROOT/'Reference.java').write_text(java,encoding='utf-8')
tsv=[]
for f in defs:
    script=f.get('transform_script','')
    size=core.TYPES.get(f['type'],f.get('length',0))
    tsv.append('\t'.join(map(str,[f['id'],f['type'],f['byte_offset'],f.get('bit_offset',0),size,scripts.get((script,f['type']=='bytes'),-1)])))
(ROOT/'definitions.tsv').write_text('\n'.join(tsv),encoding='utf-8')
jdk=Path(r'C:\Program Files\Java\jdk-1.8\bin')
subprocess.run([str(jdk/'javac.exe'),'-encoding','UTF-8',str(ROOT/'Reference.java')],check=True,capture_output=True)
db=core.open_db(sys.argv[2]); n=db.execute('SELECT count(*) FROM packets').fetchone()[0]
checked=0; boundary_errors=0; unsupported=0; mismatches=[]
for pid in (1,n//2,n):
    raw=zlib.decompress(db.execute('SELECT raw FROM packets WHERE id=?',(pid,)).fetchone()[0]); (ROOT/'packet.bin').write_bytes(raw)
    result=subprocess.run([str(jdk/'java.exe'),'-cp',str(ROOT),'Reference',str(ROOT/'packet.bin'),str(ROOT/'definitions.tsv')],capture_output=True,check=True,text=True,encoding='utf-8')
    expected=dict(line.split('\t',1) for line in result.stdout.splitlines())
    for f in defs:
        want=expected[f['id']]
        if f['type']=='unsupported': unsupported+=1; continue
        try: got=core.decode_field(raw[28:-5],f)['value']
        except ValueError:
            if want.startswith('!ERROR:'): boundary_errors+=1; continue
            mismatches.append((pid,f['id'],'PYTHON_ERROR',want)); continue
        checked+=1
        same=str(got)==want
        if not isinstance(got,str):
            try: same=math.isclose(float(got),float(want),rel_tol=1e-7,abs_tol=1e-7)
            except ValueError: pass
        if not same: mismatches.append((pid,f['id'],str(got),want))
report={'packets_tested':3,'supported_values_compared':checked,'boundary_errors_both_sides':boundary_errors,
        'unsupported_occurrences':unsupported,'script_variants':len(scripts),'mismatch_count':len(mismatches),'mismatch_examples':mismatches[:20],
        'scope':'全部协议定义在三个实际报文上的逐字段字节算法与脚本结果比较；跨协议偏移仅比较算法，不作为车辆业务语义验证。浮点数采用1e-7相对/绝对容差。'}
Path('work/java_reference_result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(report,ensure_ascii=True,indent=2))
if mismatches: sys.exit(1)
