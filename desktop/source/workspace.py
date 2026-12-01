"""SQLite metadata and reproducible local analysis batches."""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
import uuid
import unicodedata
import zipfile

import core
import presets


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class Workspace:
    def __init__(self, base):
        self.base = Path(base).resolve()
        self.data = self.base / 'data'
        self.database = self.data / 'desktop.sqlite'

    @contextmanager
    def connect(self):
        self.data.mkdir(exist_ok=True)
        db = sqlite3.connect(self.database, timeout=10)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS metadata (
                kind TEXT NOT NULL, id TEXT NOT NULL, doc TEXT NOT NULL,
                PRIMARY KEY (kind,id))""")
            with db:
                yield db
        finally:
            db.close()

    def put(self, kind, key, value):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?,?)", (kind, key, encoded(value)))

    def get(self, kind, key, fallback=None):
        with self.connect() as db:
            row = db.execute("SELECT doc FROM metadata WHERE kind=? AND id=?", (kind, key)).fetchone()
        return json.loads(row[0]) if row else fallback

    def listing(self, kind):
        with self.connect() as db:
            rows = db.execute("SELECT id,doc FROM metadata WHERE kind=? ORDER BY id", (kind,)).fetchall()
        return [(key, json.loads(value)) for key, value in rows]

    def delete(self, kind, key):
        with self.connect() as db:
            db.execute("DELETE FROM metadata WHERE kind=? AND id=?", (kind, key))

    @staticmethod
    def normalized_name(name):
        return unicodedata.normalize('NFKC',name.strip()).casefold()

    def check_name(self, kind, name, key=None, records=None):
        label={'site':'Agent','line':'线路','header':'协议头'}.get(kind,kind)
        if not name.strip():raise ValueError(f'请输入{label}名称')
        records=self.listing(kind) if records is None else records
        if any(other_key!=key and self.normalized_name(item.get('name',''))==self.normalized_name(name) for other_key,item in records):
            raise ValueError(f'{label}名称「{name.strip()}」重复，请使用其他名称。')
        return name.strip()

    def save_line(self, name, city='', key=None):
        key=key or uuid.uuid4().hex
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            records=[(row[0],json.loads(row[1])) for row in db.execute("SELECT id,doc FROM metadata WHERE kind='line'")]
            name=self.check_name('line',name,key,records)
            db.execute("INSERT OR REPLACE INTO metadata VALUES('line',?,?)",(key,encoded(dict(name=name,city=city.strip()))))
        return key

    def delete_line(self, key):
        """Remove only an unreferenced desktop line, retaining server configuration."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            records = [(kind,json.loads(doc)) for kind,doc in db.execute(
                "SELECT kind,doc FROM metadata WHERE kind IN ('protocol','protocol_index','download_binding')")]
            if any(doc.get('line')==key for _,doc in records):
                raise ValueError('该线路仍有关联的分析协议或下载关联，不能删除。请先处理关联。')
            db.execute("DELETE FROM metadata WHERE kind='line' AND id=?", (key,))

    @staticmethod
    def _check_site_duplicates(key, site, records):
        def endpoint(record):
            jump = record.get('jump') or {}
            return (jump.get('host','').rstrip('.').casefold(), str(jump.get('ssh_port','22')).lstrip('0'),
                    record.get('host','').rstrip('.').casefold(),
                    str(record.get('ssh_port','22')).lstrip('0'),record.get('directory','').rstrip('/'))

        for other_key,other in records:
            if other_key==key or other.get('mode')!='ssh':
                continue
            same_instance = site.get('instance') and site['instance']==other.get('instance')
            same_host_key = (site.get('host_key') and site['host_key']==other.get('host_key')
                             and site.get('directory')==other.get('directory'))
            if same_instance or same_host_key or endpoint(site)==endpoint(other):
                raise ValueError(f'该 Agent 已登记在Agent「{other.get("name",other_key)}」中（{other_key[:5]}）。')

    def check_site_duplicates(self, key, site):
        self._check_site_duplicates(key,site,self.listing('site'))

    def register_site(self, key, site, *, replace=False, save_credential=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            records = [(row[0],json.loads(row[1]))
                       for row in db.execute("SELECT id,doc FROM metadata WHERE kind='site'")]
            if not replace and any(other_key==key for other_key,_ in records):
                raise ValueError('该Agent标识已存在，请从左侧选择后编辑。')
            self._check_site_duplicates(key,site,records)
            site['name']=self.check_name('site',site['name'],key,records)
            if save_credential:
                save_credential()
            db.executemany("INSERT OR REPLACE INTO metadata VALUES(?,?,?)",
                           [('site',key,encoded(site)),('settings','last_site',encoded(key))])

    def save_protocol(self, protocol, line, header, *, replacing=None, unique_name=False, bundled=False):
        protocol=json.loads(encoded(protocol))
        definition=self.get('header',header,{})
        if protocol.get('format')=='custom' and definition.get('layout'):
            protocol['headerDefinitions']=[dict(id=header,rule=definition['rule'],layout=definition['layout'])]
            if 'frequency_periods' in definition:
                protocol['frequency_periods'] = definition['frequency_periods']
        core.validate_protocol(protocol)
        if not self.get('line', line) or not self.get('header', header):
            raise ValueError('请选择已配置的线路与协议头')
        if not protocol.get('name','').strip():
            raise ValueError('请输入协议组名称')
        name = self.normalized_name(protocol['name'])
        content_key = hashlib.sha256(encoded([line, header, protocol]).encode('utf-8')).hexdigest()
        groups = {}
        for message in protocol.get('messages', []):
            group = str(message.get('protocol_id', '')), message['frequency']
            groups.setdefault(group, set()).add(message.get('package_order', 1))
        entry = dict(line=line, header=header, protocol=protocol,
                     groups=[[*group, sorted(orders)] for group, orders in sorted(groups.items())])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            records = {key:json.loads(doc) for key,doc in
                       db.execute("SELECT id,doc FROM metadata WHERE kind='protocol_index'")}
            if bundled:
                if db.execute("SELECT 1 FROM metadata WHERE kind='deleted_protocol' AND id=?", (content_key,)).fetchone():
                    return None
                if content_key in records:
                    return content_key
            previous = records.get(replacing)
            if replacing is not None and (not previous or (previous['line'], previous['header']) != (line, header)):
                raise ValueError('待编辑的协议组已删除或发生变化，请重新打开列表。')

            key = replacing or content_key
            if replacing is None and not unique_name and key in records:
                stored = db.execute("SELECT doc FROM metadata WHERE kind='protocol' AND id=?", (key,)).fetchone()
                if stored and json.loads(stored[0]) == entry:
                    return key
                key = uuid.uuid4().hex
            for other_key, other in records.items():
                if (other_key == key and not unique_name) or self.normalized_name(other.get('name', '')) != name:
                    continue
                if unique_name or (other['line'], other['header']) != (line, header):
                    raise ValueError(f'协议组名称「{protocol["name"].strip()}」重复，请使用其他名称。')
                if other.get('version') == protocol.get('version'):
                    raise ValueError('协议组名称和版本重复，请使用新的版本号。')

            index = dict(line=line, header=header, groups=entry['groups'], name=protocol.get('name'),
                         version=protocol.get('version'))
            now = datetime.now()
            if previous:
                for field in ('import_date', 'last_edited'):
                    if field in previous:
                        index[field] = previous[field]
                stored = db.execute("SELECT doc FROM metadata WHERE kind='protocol' AND id=?", (key,)).fetchone()
                if stored and json.loads(stored[0]) != entry:
                    index['last_edited'] = now.isoformat(timespec='seconds')
            else:
                index['import_date'] = now.date().isoformat()
            if 'frequency_periods' in protocol:
                index['frequency_periods'] = protocol['frequency_periods']
            db.executemany("INSERT OR REPLACE INTO metadata VALUES(?,?,?)",
                           [('protocol',key,encoded(entry)), ('protocol_index',key,encoded(index))])
            db.execute("DELETE FROM metadata WHERE kind='deleted_protocol' AND id=?", (key,))
        return key

    def delete_protocol(self, key):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            removed = db.execute("DELETE FROM metadata WHERE kind='protocol_index' AND id=?", (key,))
            if not removed.rowcount:
                raise ValueError('所选协议组已不存在，请刷新列表。')
            db.execute("DELETE FROM metadata WHERE kind='protocol' AND id=?", (key,))
            db.execute("INSERT OR REPLACE INTO metadata VALUES('deleted_protocol',?,?)", (key, encoded(True)))

    def save_header(self, key, header):
        """Keep legacy snapshots readable; header definitions have no user version."""
        if header.get('rule') is not None:
            from header_rules import validate_rule
            validate_rule(header['rule'])
        self.put('header',key,header)

    def update_header_metadata(self, key, name, description):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            records = [(item_key, json.loads(doc)) for item_key, doc in
                       db.execute("SELECT id,doc FROM metadata WHERE kind='header'")]
            header = next((item for item_key, item in records if item_key == key), None)
            if header is None:
                raise ValueError('所选协议头已不存在，请刷新列表。')
            header['name'] = self.check_name('header', name, key, records)
            header['description'] = description.strip()
            db.execute("UPDATE metadata SET doc=? WHERE kind='header' AND id=?", (encoded(header), key))
        return header

    def store_header_definition(self, header, key=None):
        from header_rules import definition_fingerprint
        identity=definition_fingerprint(header)
        if not header.get('name','').strip(): raise ValueError('请输入协议头名称')
        content=dict(header,version=identity)
        old=self.get('header',key) if key else None
        # Structure changes always create a new identity, preserving all references.
        if old and old.get('rule') is not None:
            if definition_fingerprint(old)!=identity:
                key=None
            elif 'frequency_periods' in old:
                content['frequency_periods'] = old['frequency_periods']
        records=self.listing('header')
        matching=next((other_key for other_key,other in records if other_key!=key and other.get('rule') is not None and definition_fingerprint(other)==identity),None)
        content['name']=self.check_name('header',content['name'],key or matching,records)
        if matching:return matching,False
        key=key or uuid.uuid4().hex
        self.save_header(key,content)
        return key,True

    def import_headers(self):
        preset_file = self.base / 'header-presets.json'
        headers = json.loads(preset_file.read_text('utf-8')) if preset_file.exists() else {}
        for key, header in headers.items():
            header.update(format={'shenzhen12':'sz12', 'shenzhen3':'sz3', 'shenzhen6':'sz6'}.get(key,''),
                          version='1.0.0')
            if self.get('header', key) is None:
                self.save_header(key, header)
    def import_bundled(self):
        if self.get('settings', 'bundled_imported'):
            return
        self.import_headers()
        for path in sorted((self.base / 'protocols').rglob('*.json')):
            protocol = core.load_protocol(path)
            self.import_legacy_protocol(protocol, bundled=True)
        self.put('settings', 'bundled_imported', True)

    def import_presets(self):
        if self.get('settings', 'legacy_presets_imported'):
            return
        old = presets.PresetStore(self.base / 'signal-presets')
        items, errors = old.listing()
        for key, data in items:
            if self.get('preset', key) is None:
                self.put('preset', key, data)
        if errors:
            raise ValueError('\n'.join(errors))
        self.put('settings', 'legacy_presets_imported', True)

    def import_legacy_protocol(self, protocol, *, bundled=False):
        line_ids = {'sz3':'shenzhen3', 'sz6':'shenzhen6', 'sz6b':'shenzhen6b', 'sz12':'shenzhen12'}
        fmt = protocol.get('format', '')
        name = protocol.get('name') or '旧协议'
        line = line_ids.get(fmt)
        if line is None:
            line = 'legacy-' + hashlib.sha256(name.encode()).hexdigest()[:12]
        if not self.get('line', line):
            self.put('line', line, dict(name=name, city='深圳' if fmt in line_ids else ''))
        header = line if fmt in ('sz12','sz3','sz6') and self.get('header',line) else fmt or 'default'
        if not self.get('header', header):
            self.put('header', header, dict(name=header, format=fmt))
        return self.save_protocol(protocol, line, header, bundled=bundled)

    def batch_directory(self, key):
        path = self.data / key
        if Path(key).name != key or path.is_symlink() or path.resolve().parent != self.data.resolve():
            raise ValueError('批次路径超出 data 目录')
        return path

    def rebuild_inputs(self, key):
        root = self.batch_directory(key)
        batch = self.get('batch', key)
        files = []
        for saved in batch['files']:
            info = core.inspect_file(root / saved['path'])
            origin = saved
            seen = {key}
            # Older rebuilt batches recorded their parent's backup as the original.
            while not origin.get('archive'):
                previous = Path(origin['original'])
                if not previous.is_absolute() or not previous.is_relative_to(self.data):
                    break
                parts = previous.relative_to(self.data).parts
                if len(parts) != 4 or parts[1] != 'source' or parts[0] in seen:
                    break
                seen.add(parts[0])
                ancestor = self.get('batch', parts[0], {})
                match = next((item for item in ancestor.get('files', [])
                              if self.data / parts[0] / item['path'] == previous and
                              item.get('sha256') and item['sha256'] == origin.get('sha256')), None)
                if not match:
                    break
                origin = match
            info.update(original=origin['original'], archive=origin.get('archive'),
                        parent_batch=key, parent_file=saved['path'], sha256=saved.get('sha256'))
            files.append(info)
        return files

    def new_batch(self, files, column, protocol, cancel, progress, selection=None, key=None):
        if not files:
            raise ValueError('请选择至少一个 Parquet 文件')
        if key is None:
            key = datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:12]
            root = self.batch_directory(key)
            self.data.mkdir(exist_ok=True)
            backup = sum(item['size'] for item in files)
            def staged_on_data(item):
                staged = item.get('staged')
                return staged and staged.is_file() and staged.stat().st_dev == self.data.stat().st_dev
            additional = sum(item['size'] for item in files if not staged_on_data(item))
            estimate = sum(max(item['size'], item.get('uncompressed', 0)) + 256 * item.get('rows', 0)
                           for item in files) + 64 * 1024
            free = shutil.disk_usage(self.data).free
            progress(f'备份总量 {backup:,} B，预计分析库 {estimate:,} B（估算），数据盘可用 {free:,} B', 0)
            if free < additional + estimate:
                raise OSError(f'数据盘空间不足：还需备份 {additional:,} B，分析库预计 {estimate:,} B，可用 {free:,} B')
            root.mkdir()
            batch = dict(state='备份中', created=datetime.now().isoformat(timespec='seconds'),
                         analysis='车辆原始数据分析.railview', protocol_version=protocol.get('version',''),
                         protocol_name=protocol.get('name',''), selection=selection,
                         column=column, estimated_analysis_bytes=estimate, files=[])
            for number, item in enumerate(files, 1):
                saved = dict(original=item.get('original', item['path']), archive=item.get('archive'),
                             path=f"source/F{number:04d}/{Path(item['path']).name}", size=item['size'])
                for field in ('sha256', 'parent_file'):
                    if item.get(field):
                        saved[field] = item[field]
                if item.get('parent_batch'):
                    batch['parent_batch'] = item['parent_batch']
                batch['files'].append(saved)
            self.put('batch_protocol', key, protocol)
        else:
            root = self.batch_directory(key)
            batch = self.get('batch', key)
            protocol = self.get('batch_protocol', key, batch.get('protocol'))
            if batch['state'] == '完成':
                raise ValueError('批次已完成')
            if (root / batch['analysis']).exists():
                batch['analysis'] = f"车辆原始数据分析-{uuid.uuid4().hex[:8]}.railview"
        self.put('batch', key, batch)
        phase = '备份'
        try:
            for index, item in enumerate(batch['files'], 1):
                target = root / item['path']
                target.parent.mkdir(parents=True, exist_ok=True)
                if item.get('sha256') and target.is_file():
                    with target.open('rb') as stream:
                        if digest_stream(stream, cancel) == item['sha256']:
                            continue
                if cancel.is_set():
                    raise InterruptedError('批次备份已取消')
                progress(f'正在备份源文件 {index}/{len(batch["files"])}', 0)
                temporary = target.with_suffix(target.suffix + '.part')
                try:
                    staged = files[index-1].get('staged')
                    parent_file = None
                    if item.get('parent_file'):
                        parent_file = self.batch_directory(batch['parent_batch']) / item['parent_file']
                    if staged and staged.is_file() and staged.stat().st_dev == target.parent.stat().st_dev:
                        if cancel.is_set():
                            raise InterruptedError('批次备份已取消')
                        with staged.open('rb') as stream:
                            digest = digest_stream(stream, cancel)
                        if digest != item['sha256']:
                            raise OSError('暂存文件校验失败，请重新添加 ZIP')
                        os.replace(staged, temporary)
                    elif (staged and staged.is_file()) or (parent_file and parent_file.is_file()):
                        source = staged if staged and staged.is_file() else parent_file
                        with source.open('rb') as stream, temporary.open('wb') as output:
                            digest = digest_stream(stream, cancel, output)
                    elif item['archive']:
                        with zipfile.ZipFile(item['archive']) as archive, archive.open(item['original']) as stream, temporary.open('wb') as output:
                            digest = digest_stream(stream, cancel, output)
                    else:
                        with Path(item['original']).open('rb') as stream, temporary.open('wb') as output:
                            digest = digest_stream(stream, cancel, output)
                    if temporary.stat().st_size != item['size']:
                        raise OSError('源文件大小已变化，请重新添加文件')
                    if item.get('sha256') and item['sha256'] != digest:
                        raise OSError('源文件校验值已变化，请建立新批次')
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
                item['sha256'] = digest
                self.put('batch', key, batch)
            if cancel.is_set():
                raise InterruptedError('批次备份已取消')
            phase = '分析'
            estimate = batch.get('estimated_analysis_bytes', 0)
            free = shutil.disk_usage(self.data).free
            if free < estimate:
                raise OSError(f'分析库预计需要 {estimate:,} B，数据盘可用 {free:,} B。原件备份已保留，可释放空间后重试。')
            batch['state'] = '分析中'
            self.put('batch', key, batch)
            target = root / batch['analysis']
            sources = [str(root / item['path']) for item in batch['files']]
            def rows_progress(rows, total, packets, bad):
                progress(f'已读 {rows:,}/{total:,} 行 · {packets:,} 个报文 · {bad:,} 个结构异常',
                         100 * rows / max(total, 1))
            result = core.import_files(sources, batch['column'], protocol, target, cancel, rows_progress)
            batch.update(state=result['state'], error='')
            return target, result
        except Exception as exc:
            batch.update(state=f'{phase}{"已取消" if isinstance(exc, InterruptedError) else "失败"}', error=str(exc))
            raise
        finally:
            self.put('batch', key, batch)

    def remove_batch(self, key):
        root = self.batch_directory(key)
        if self.get('batch', key) is None:
            raise ValueError('批次不存在')
        if root.exists():
            shutil.rmtree(root)
        with self.connect() as db:
            db.execute('DELETE FROM metadata WHERE kind IN (?,?) AND id=?', ('batch','batch_protocol',key))


def digest_stream(stream, cancel, output=None):
    digest = hashlib.sha256()
    while block := stream.read(1024 * 1024):
        if cancel.is_set():
            raise InterruptedError('读取备份已取消')
        if output is not None:
            output.write(block)
        digest.update(block)
    return digest.hexdigest()


def manifest_query(archive):
    try:
        manifest = archive.getinfo('manifest.json')
        if manifest.file_size <= 1024 * 1024:
            query = json.loads(archive.read(manifest)).get('query')
            if isinstance(query, dict) and isinstance(query.get('header') or {}, dict):
                return query
    except (KeyError, ValueError, AttributeError, OSError, RuntimeError, zipfile.BadZipFile):
        pass
    return {}


def archive_queries(files):
    queries = {}
    for item in files:
        path = item.get('archive')
        if not path:
            continue
        if 'manifest_query' in item:
            query = item['manifest_query']
            if path in queries and queries[path] != query:
                query = {}
            queries[path] = query
        elif path not in queries:
            try:
                with zipfile.ZipFile(path) as archive:
                    queries[path] = manifest_query(archive)
            except (OSError, zipfile.BadZipFile):
                queries[path] = {}
    return queries


def inspect_inputs(paths, cancel, staging_dir=None):
    from tempfile import TemporaryDirectory
    result = []
    for path in paths:
        if cancel.is_set():
            raise InterruptedError('读取文件已取消')
        if Path(path).suffix.lower() != '.zip':
            result.append(core.inspect_file(path))
            continue
        folder = Path(path).resolve().parent
        with zipfile.ZipFile(path) as archive:
            query = manifest_query(archive)
            files = [item for item in archive.infolist() if not item.is_dir() and
                     PurePosixPath(item.filename).suffix.lower() == '.parquet']
            if not files:
                raise ValueError(f'{path} 内没有 Parquet 文件')
            if len({item.filename for item in files}) != len(files):
                raise ValueError(f'{path} 含重复的 ZIP 条目')
            for item in files:
                name = PurePosixPath(item.filename).name
                if Path(name).name != name or any(c in name for c in '\\/:') or stat.S_ISLNK(item.external_attr >> 16):
                    raise ValueError('ZIP 内的 Parquet 文件名称无效')
                if staging_dir is not None:
                    Path(staging_dir).mkdir(parents=True, exist_ok=True)
                owner = TemporaryDirectory(prefix='rail-parquet-', dir=staging_dir)
                try:
                    temp = owner.name
                    local = Path(temp) / name
                    if shutil.disk_usage(temp).free < item.file_size:
                        raise OSError(f'ZIP 暂存盘空间不足：{temp}，此条目需 {item.file_size:,} B')
                    with archive.open(item) as source, local.open('wb') as output:
                        digest = digest_stream(source, cancel, output)
                    info = core.inspect_file(local)
                    info.update(path=item.filename, archive=str(folder / Path(path).name))
                    info.update(staged=local, staging_owner=owner, sha256=digest, manifest_query=query)
                    result.append(info)
                except BaseException:
                    owner.cleanup()
                    raise
    return result


def review_analysis_inputs(files, workspace, cancel):
    """Probe a bounded sample. Packet structure can suggest a protocol family, not prove its version."""
    import pyarrow.parquet as pq

    columns = sorted(set.intersection(*(set(name for name, kind in item['columns'] if 'binary' in kind)
                                        for item in files))) if files else []
    if not columns:
        return columns, {}, None
    workspace.import_bundled()
    catalog = [(key, entry['protocol']) for key, entry in workspace.listing('protocol')
               if entry['protocol'].get('messages') and entry['protocol'].get('format') != 'collection']
    samples = {}
    required = {index for index, item in enumerate(files) if item['rows']}
    fully_sampled_columns = set()
    for index, item in enumerate(files[:12]):
        if cancel.is_set():
            raise InterruptedError('试读已取消')
        source = item.get('staged') or (None if item.get('archive') else Path(item['path']))
        if source is None or not source.is_file():
            continue
        with pq.ParquetFile(source) as parquet:
            if parquet.num_row_groups == 0 or parquet.metadata.row_group(0).total_byte_size > 32 * 1024**2:
                continue
            batch = next(parquet.iter_batches(batch_size=6, columns=columns, row_groups=[0]), None)
        if batch is None:
            continue
        for column in columns:
            for raw in batch.column(batch.schema.get_field_index(column)).to_pylist():
                if raw and len(raw) <= 512 * 1024:
                    samples.setdefault(column, []).append((index, raw))
    scores = {}
    for column, rows in samples.items():
        matches = []
        covered = set()
        for key, protocol in catalog:
            if cancel.is_set():
                raise InterruptedError('试读已取消')
            matched = 0
            mapping = protocol.get('vehicle_mapping', {})
            for index, raw in rows:
                try:
                    for _, packet, error in core.split_protocol_packets(raw, protocol):
                        if error:
                            continue
                        header = core.parse_protocol_header(packet, protocol)
                        if mapping and header['project'] + header['train'] not in mapping:
                            continue
                        if core.matching_message_groups(header, protocol):
                            matched += 1
                            covered.add(index)
                            break
                except (ValueError, IndexError, OverflowError):
                    continue
            if matched:
                matches.append((key, protocol.get('name', key), protocol.get('version', ''), matched,
                                len(rows), core.protocol_digest(protocol)))
        scores[column] = sorted(matches, key=lambda row: (-row[3], row[1], row[2]))
        if required and required <= covered:
            fully_sampled_columns.add(column)
    verified = [column for column in columns if column in fully_sampled_columns]
    preferred = columns[0] if len(columns) == 1 else verified[0] if len(verified) == 1 else None
    return columns, scores, preferred


class SQLitePresets(presets.PresetStore):
    def __init__(self, workspace):
        self.workspace = workspace

    def read(self, key):
        item = self.workspace.get('preset', key)
        if item is None:
            raise ValueError('组合不存在')
        return self.validate(item)

    def listing(self):
        items, errors = [], []
        for key, item in self.workspace.listing('preset'):
            try:
                items.append((key, self.validate(item)))
            except ValueError as exc:
                errors.append(f'{key}: {exc}')
        return sorted(items, key=lambda entry: (entry[1]['name'].casefold(), entry[0])), errors

    def write(self, key, data):
        self.workspace.put('preset', key, data)

    def delete(self, key):
        self.workspace.delete('preset', key)

