#!/bin/bash
# probe.sh LABEL KEY... : press keys (300 ms, 1.5 s apart), then print hook counters
L=$1; shift
for k in "$@"; do ./mon.sh "sendkey $k 300" >/dev/null; sleep 1.5; done
./mon.sh "screendump /tmp/a6kb/s.ppm" >/dev/null; python3 -I ../bench-scripts/ppm2png.py /tmp/a6kb/s.ppm build/probe_$L.png
python3 -I pf_install.py status --json 2>&1 | python3 -c "import sys,json;t=sys.stdin.read();j=json.loads(t[t.index('{'):]);s=j['state'];print('$L','pid',j['pid'],'start',j['im_start_ticks'],'calls',s['hook_calls'],'anim',s['anim_tuned'],'grid',s['grid_tuned'],'clamp',s['cur_clamped'],'per-hook',[s[k] for k in s if k.startswith('calls_')])"
