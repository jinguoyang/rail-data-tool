#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ ! -f config.properties ]]; then
    echo 'Copy config.example.properties to config.properties and edit the HDFS/job paths first.' >&2
    exit 1
fi
java_bin="${JAVA_HOME:+$JAVA_HOME/bin/}java"
exec "$java_bin" -Xms256m -Xmx2g -Dfile.encoding=UTF-8 \
    -jar rail-data-agent-2.1.13.jar config.properties
