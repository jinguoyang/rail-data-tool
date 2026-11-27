"""Create a Java management JAR with its JSON and SQLite dependencies."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import sys

target=Path(sys.argv[1])
destination=Path(sys.argv[2])
seen=set()
with ZipFile(destination,'w',ZIP_DEFLATED) as result:
    for source in [target/('rail-data-agent-'+sys.argv[3]+'.jar'),*sorted((target/'lib').glob('*.jar'))]:
        if source.parent.name=='lib' and not source.name.startswith(('jackson-','sqlite-jdbc','slf4j-api','slf4j-reload4j','reload4j')):
            continue
        with ZipFile(source) as package:
            for entry in package.infolist():
                name=entry.filename
                if name in seen or name.upper().endswith(('.SF','.RSA','.DSA')) or name=='META-INF/MANIFEST.MF':
                    continue
                seen.add(name)
                result.writestr(entry,package.read(entry))
