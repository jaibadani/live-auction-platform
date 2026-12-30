#!/bin/sh
# Copy the primary on the first start, then follow it. Local development only.
set -e
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  export PGPASSWORD=replicator
  until pg_isready -q -h postgres -U replicator; do sleep 1; done
  pg_basebackup -h postgres -U replicator -D "$PGDATA" --write-recovery-conf --wal-method=stream
  chmod 0700 "$PGDATA"
fi
exec postgres -c max_connections=300 -c hot_standby_feedback=on
