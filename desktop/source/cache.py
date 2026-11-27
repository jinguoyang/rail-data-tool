"""Disposable persistent signal cache; analysis and protocol identity are mandatory."""
import hashlib
import json
from pathlib import Path
import sqlite3

class SignalCache:
    def __init__(self,analysis,protocol_hash,mode='parsed'):
        p=Path(analysis).resolve(); stat=p.stat()
        self.path=Path(str(p)+'.signals.sqlite')
        self.db=sqlite3.connect(self.path,timeout=10)
        self.db.execute('CREATE TABLE IF NOT EXISTS values_cache(identity TEXT, packet INTEGER, signal TEXT, value TEXT, PRIMARY KEY(identity,packet,signal))')
        self.db.commit()
        self.db.execute('BEGIN')
        self.identity=hashlib.sha256(json.dumps([str(p),stat.st_size,stat.st_mtime_ns,protocol_hash,'decoder-v05-raw-header',mode]).encode()).hexdigest()
        self.hits=self.misses=0
    def decode(self,decoder,packet,raw,ids):
        values={}; missing=[]
        for fid in ids:
            r=self.db.execute('SELECT value FROM values_cache WHERE identity=? AND packet=? AND signal=?',(self.identity,packet,fid)).fetchone()
            if r:
                v=json.loads(r[0]); self.hits+=1
                if v is not None: values[fid]=v
            else: missing.append(fid); self.misses+=1
        errors=[]
        if missing:
            found,errors=decoder.decode(raw(),missing); values.update(found)
            # Error packets are retried, never cached as valid/missing data.
            if not errors:
                self.db.executemany('INSERT OR REPLACE INTO values_cache VALUES (?,?,?,?)',[(self.identity,packet,f,json.dumps(found.get(f),ensure_ascii=False)) for f in missing])
        return values,errors
    def commit(self):
        self.db.commit()
        self.db.execute('BEGIN')
    def close(self): self.db.commit(); self.db.close()
