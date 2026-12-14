#!/usr/bin/env bash
# Keep idx2 free during the engram A/B: unload any llama-swap model that touches idx2.
# Stops when ./stop exists or after $1 seconds (default 5400).
END=$(( $(date +%s) + ${1:-5400} ))
cd "$(dirname "$0")"
while [[ $(date +%s) -lt $END && ! -e stop ]]; do
  for m in $(curl -s -m 5 127.0.0.1:9090/running | python3 -c "import json,sys
ok={'coding','small','small-uncensored','gemma-31b','chat-uncensored-q6'}
print(' '.join(m['model'] for m in json.load(sys.stdin)['running'] if m['model'] not in ok))" 2>/dev/null); do
    curl -s -m 30 -X POST "127.0.0.1:9090/api/models/unload/$m" -o /dev/null
    echo "[$(date -u +%T)] unloaded $m" >> guard.log
  done
  sleep 3
done
rm -f stop pid
