"""Import a comm_original_signal_new export into an existing analysis protocol draft."""
from collections import defaultdict
from copy import deepcopy
import csv
import io
from pathlib import Path

from core import validate_protocol
from transforms import compile_transform


REQUIRED = {'id', 'protocol_id', 'name_cn', 'name_en', 'byte_offset', 'bit_offset',
            'data_type', 'frames_type', 'package_order'}
TYPES = {
    'BOOLEAN1': 'bool', 'INTEGER8': 's8', 'INTEGERS8': 's8', 'INTEGER16': 's16',
    'INTEGERS16': 's16', 'INTEGER32': 's32', 'UNSIGNED8': 'u8', 'UNSIGNEDS8': 'u8',
    'UNSIGNED16': 'u16', 'UNSIGNEDS16': 'u16', 'UNSIGNED32': 'u32', 'UNSIGNEDS32': 'u32',
}
METADATA = ('result_type', 'target_id', 'target_name', 'port_no', 'ifRepeat', 'fault_flag', 'signal_type')


def integer(row, key, maximum, default=None):
    value = row[key].strip()
    if not value and default is not None:
        return default
    try:
        result = int(value, 10)
    except ValueError as error:
        raise ValueError(f'{key} 须为整数') from error
    if not 0 <= result <= maximum:
        raise ValueError(f'{key} 须为 0 到 {maximum} 的整数')
    return result


def load(path, base):
    data = Path(path).read_bytes()
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('gb18030')
    rows = csv.DictReader(io.StringIO(text, newline=''), strict=True)
    columns = rows.fieldnames or []
    missing = REQUIRED - set(columns)
    if missing:
        raise ValueError('缺少 CSV 字段：' + '、'.join(sorted(missing)))
    if len(columns) != len(set(columns)):
        raise ValueError('CSV 表头存在重复字段')

    groups = defaultdict(list)
    ids, unsupported = set(), set()
    try:
        for row in rows:
            if None in row or any(value is None for value in row.values()):
                raise ValueError('字段数量与 CSV 表头不一致')
            fid, pid = row['id'].strip(), row['protocol_id'].strip()
            if not fid or not pid or fid.startswith('@'):
                raise ValueError('id 和 protocol_id 不能为空，id 不能以 @ 开头')
            if fid in ids:
                raise ValueError(f'信号 ID 重复：{fid}')
            ids.add(fid)
            dtype = ''.join(row['data_type'].split()).upper()
            if not dtype:
                raise ValueError('data_type 不能为空')
            frequency = integer(row, 'frames_type', 0xffffff)
            order = integer(row, 'package_order', 65535)
            signal = {key: row.get(key, '') for key in ('name_en', 'unit', 'location', 'subsystem', 'remark')}
            signal.update(id=fid, name=row['name_cn'] or row['name_en'] or fid, source_type=dtype,
                          type=TYPES.get(dtype, 'unsupported'), endian='big',
                          byte_offset=integer(row, 'byte_offset', 2**31-1),
                          bit_offset=integer(row, 'bit_offset', 7, default=0))
            if dtype in ('BOOLEAN2', 'UNSIGNED10'):
                signal.update(type='bits_msb', bit_length=2 if dtype == 'BOOLEAN2' else 10)
            if dtype.startswith('BYTE') and dtype[4:].isdigit() and 1 <= int(dtype[4:]) <= 65535:
                signal.update(type='bytes', length=int(dtype[4:]))
            if signal['type'] == 'unsupported':
                unsupported.add(fid)
            script = row.get('parse_script', '').strip()
            if script:
                try:
                    compile_transform(script)
                except (ValueError, SyntaxError, RecursionError):
                    signal['unavailable_script'] = script
                    unsupported.add(fid)
                else:
                    signal['transform_script'] = script
            metadata = {key: row[key] for key in METADATA if row.get(key)}
            if metadata:
                signal['source_metadata'] = metadata
            groups[pid, frequency, order].append(signal)
    except (ValueError, csv.Error) as error:
        raise ValueError(f'CSV 第 {rows.line_num} 行：{error}') from error
    if not groups:
        raise ValueError('CSV 没有信号记录')

    protocol = deepcopy(base)
    protocol.update(source_table='comm_original_signal_new',
                    messages=[dict(protocol_id=pid, frequency=frequency, package_order=order, signals=signals)
                              for (pid, frequency, order), signals in sorted(groups.items())],
                    unsupported_signal_ids=sorted(unsupported))
    if protocol.get('format') == 'custom':
        protocol.setdefault('frequency_periods', {})
    pids = {pid for pid, _, _ in groups}
    protocol.pop('default_protocol_id', None)
    if len(pids) == 1:
        protocol['default_protocol_id'] = next(iter(pids))
    return validate_protocol(protocol)
