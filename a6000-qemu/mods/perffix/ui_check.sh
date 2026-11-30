#!/bin/bash
# ui_check.sh LABEL: MENU open -> screendump, MENU close -> screendump; LIVE if both differ from before
D="$(cd "$(dirname "$0")" && pwd)"
s(){ "$D/mon.sh" "screendump /tmp/a6kb/u$1.ppm" >/dev/null; md5 -q /tmp/a6kb/u$1.ppm; }
a=$(s 0); "$D/mon.sh" 'sendkey m 300' >/dev/null; sleep 3; b=$(s 1); "$D/mon.sh" 'sendkey m 300' >/dev/null; sleep 3; c=$(s 2)
if [ "$a" != "$b" ] && [ "$b" != "$c" ]; then echo "UI $1: LIVE"; else echo "UI $1: NO-RESPONSE ($a $b $c)"; fi
