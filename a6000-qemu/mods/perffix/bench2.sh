#!/bin/bash
# bench2.sh TAG OUT.jsonl [ROUNDS]
# Measures the return-to-shooting-screen transition (the only place the a6000 UI
# reaches a PerfFix hook: initAnimate). For each context: open it, wait, then burst.py
# sends the closing key and takes 80 screendumps; changes/last_change_s = how long the
# screen keeps changing after the key.
set -u
TAG=$1 OUT=$2 R=${3:-6}
D="$(cd "$(dirname "$0")" && pwd)"
burst(){ python3 -I "$D/burst2.py" "$1" 80 "$TAG:$2:$1" 300 >> "$OUT"; sleep 2; }
k(){ "$D/mon.sh" "sendkey $1 300" >/dev/null; sleep 3; }
for r in $(seq 1 "$R"); do
  k m;    burst m menu-close
  k f;    burst f fn-close
  k down; burst m ev-close
done
python3 - "$OUT" "$TAG" <<'EOF'
import json,sys,collections,statistics as S
g=collections.defaultdict(list)
for l in open(sys.argv[1]):
    if not l.strip(): continue
    r=json.loads(l); t,ctx,k=r['tag'].split(':')
    if t==sys.argv[2]: g[ctx].append(r)
for ctx,v in g.items():
    lc=[r['last_change_s'] for r in v if r['last_change_s'] is not None]
    fc=[r['first_change_s'] for r in v if r['first_change_s'] is not None]
    ch=[r['changes'] for r in v]
    print('%-6s %-10s n=%d  changes mean %.1f [%s]  first %.3f  last mean %.3f median %.3f [%s]'%(
        sys.argv[2],ctx,len(v),S.mean(ch),','.join(map(str,ch)),S.median(fc) if fc else -1,
        S.mean(lc) if lc else -1,S.median(lc) if lc else -1,','.join('%.2f'%x for x in lc)))
EOF
