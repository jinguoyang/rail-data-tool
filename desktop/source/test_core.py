import csv
import json
import struct
import threading
import zlib
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
import core
from transforms import transform,compile_transform


def packet(payload=b'\xff\xfe\x12\x34',train=b'70',millis=(1,36)):
    return bytes.fromhex('AAABAC000032')+b'\x00PM196'+train.rjust(6,b'\x00')+bytes([26,9,16,10,13,29,*millis])+len(payload).to_bytes(2,'big')+payload+bytes.fromhex('8512BABBBC')


def test_header_and_frame_boundaries():
    p=packet(); h=core.parse_header(p)
    assert h['project']=='PM196' and h['train']=='70'
    assert h['time']=='2026-09-16 10:13:29.136'
    parts=list(core.split_packets(p+p+b'bad'))
    assert [x[0] for x in parts]==[0,len(p),2*len(p)]
    assert b''.join(x[1] for x in parts)==p+p+b'bad'
    assert parts[-1][2]


@pytest.mark.parametrize('raw',[b'',packet()[:-1],b'BAD'+packet()[3:],packet(millis=(10,0)),packet()[:-3]+b'BAD'])
def test_bad_packet_does_not_become_valid(raw):
    with pytest.raises(ValueError): core.parse_header(raw)


@pytest.mark.parametrize('typ,expected',[('u8',255),('s8',-1),('u16',65534),('s16',-2),('u32',4294840884),('s32',-126412)])
def test_integer_types(typ,expected):
    f={'type':typ,'byte_offset':0}
    assert core.decode_field(bytes.fromhex('FFFE1234'),f)['value']==expected


def test_little_endian_and_float():
    assert core.decode_field(b'\x01\x02',{'type':'u16','byte_offset':0,'endian':'little'})['value']==513
    assert core.decode_field(struct.pack('>f',12.5),{'type':'f32','byte_offset':0})['value']==12.5
    with pytest.raises(ValueError): core.decode_field(struct.pack('>f',float('nan')),{'type':'f32','byte_offset':0})


def test_bits_match_fastparse_convention():
    raw=bytes.fromhex('A5D0')
    assert core.decode_field(raw,{'type':'bool','byte_offset':0,'bit_offset':0})['value']==1
    assert core.decode_field(raw,{'type':'bool','byte_offset':0,'bit_offset':1})['value']==0
    assert core.decode_field(raw,{'type':'bits_msb','byte_offset':0,'bit_offset':3,'bit_length':10})['value']==0b0101110100


def test_field_bounds_and_unsupported():
    with pytest.raises(ValueError,match='越界'): core.decode_field(b'\0',{'type':'u16','byte_offset':0})
    with pytest.raises(ValueError,match='未支持'): core.decode_field(b'\0',{'type':'unsupported','byte_offset':0,'source_type':'LCUWOSB_5'})


def test_safe_transforms():
    assert transform('result = String.format("%.1f", (value-550) * 0.1);',555)==(.5,'0.5')
    assert transform('result=String.format("%d.%02d",(value>>8) & 0x00FF,value & 0x00FF);',0x0102)==('1.02','1.02')
    assert transform('result = String.valueOf(Float.intBitsToFloat((int)value));',0x3f800000)[0]==1.0
    assert transform('result = String.format("%d.%d.%d", value[0] & 0xFF,value[1] & 0xFF, value[2] & 0xFF); ',[-1,0,1])[0]=='255.0.1'
    with pytest.raises(ValueError): compile_transform('result = Runtime.getRuntime().exec("bad");')
    with pytest.raises(ValueError): compile_transform('result = String.format("%d", value.__class__);')


def test_import_roundtrip_bad_rows_mapping_and_export(tmp_path):
    raw=packet()
    source=tmp_path/'test.parquet'; pq.write_table(pa.table({'data':pa.array([raw,raw+raw,b'bad',None],type=pa.binary())}),source)
    protocol=core.default_protocol()
    protocol['vehicle_mapping']={'PM19670':{'vehicle_code':'1270','protocol_id':'90'}}
    protocol['messages']=[{'frequency':50,'protocol_id':'90','signals':[{'id':'speed','name':'速度','type':'s16','byte_offset':0,'scale':.1}]}]
    db_path=tmp_path/'analysis.railview'
    result=core.import_files([source],'data',protocol,db_path)
    assert result=={'rows':4,'packets':5,'errors':2,'state':'完成'}
    db=core.open_db(db_path)
    rows=db.execute('SELECT * FROM packets ORDER BY id').fetchall()
    assert rows[0]['train']=='1270' and zlib.decompress(rows[0]['raw'])==raw
    assert rows[2]['part']==2 and rows[2]['byte_offset']==len(raw)
    vals,errs=core.Decoder(protocol).decode(raw,['speed']); assert vals['speed']['value']==-.2 and not errs
    count,data=core.page(db,*core.filters(train='1270')); assert count==3
    out=tmp_path/'output.csv'; assert core.export_csv(db,out,'1=1',[],['speed'])==5
    with out.open(encoding='utf-8-sig',newline='') as f: exported=list(csv.reader(f))
    assert exported[1][-1]=='-0.2' and exported[-1][-2]
    assert core.metadata(db)['state']=='完成'
    with pytest.raises(FileExistsError): core.import_files([source],'data',protocol,db_path)
    with pytest.raises(Exception): db.execute('DELETE FROM packets')
    db.close()


def test_cancel_preserves_partial_state(tmp_path):
    source=tmp_path/'test.parquet'; pq.write_table(pa.table({'data':[packet()]*10}),source)
    event=threading.Event(); event.set(); path=tmp_path/'cancel.railview'
    r=core.import_files([source],'data',core.default_protocol(),path,event)
    assert r['state']=='已取消（部分结果）' and r['rows']==0
    db=core.open_db(path); assert core.metadata(db)['state']==r['state']; db.close()


def test_filter_validation():
    with pytest.raises(ValueError): core.filters(start='2026-09-17',end='2026-09-16')
    with pytest.raises(ValueError): core.filters(start='bad')
    where,args=core.filters(train="' OR 1=1 --")
    assert args==["' OR 1=1 --"] and 'OR' not in where


def test_protocol_mapping_isolates_versions():
    p=core.default_protocol(); p['vehicle_mapping']={'PM19670':{'protocol_id':'90','vehicle_code':'1270'}}
    p['messages']=[{'frequency':50,'protocol_id':'89','signals':[{'id':'other','type':'u8','byte_offset':0}]}]
    assert not core.Decoder(p).decode(packet(),['other'])[0]


def test_chart_and_raw_bundle_preserve_edges(tmp_path):
    import zipfile,hashlib
    raws=[packet(bytes([i,0,0,0])) for i in range(40)]
    source=tmp_path/'samples.parquet'; pq.write_table(pa.table({'data':raws}),source)
    p=core.default_protocol(); p['messages']=[{'frequency':50,'signals':[{'id':'s','type':'u8','byte_offset':0}]}]
    path=tmp_path/'test.railview'; core.import_files([source],'data',p,path)
    db=core.open_db(path)
    traces,n,sampled,stats=core.chart_points(db,'s','1=1',[],max_points=12)
    points=[v for values in traces.values() for v in values if v]
    assert n==40 and sampled and stats['numeric']==40
    assert min(x[1] for x in points)==0 and max(x[1] for x in points)==39
    bundle=tmp_path/'raw.zip'; assert core.export_raw_bundle(db,bundle,'1=1',[])==40
    with zipfile.ZipFile(bundle) as z:
        binary=z.read('packets.bin'); assert binary==b''.join(raws)
        assert json.loads(z.read('manifest.json'))['sha256']==hashlib.sha256(binary).hexdigest()
        assert len(list(csv.reader(z.read('index.csv').decode('utf-8-sig').splitlines())))==41
    db.close()
