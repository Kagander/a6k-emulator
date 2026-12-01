#!/bin/bash
exec python3 -I /Users/kmdr/Documents/a6k-emulator/a6000-qemu/tools/mon.py /tmp/a6kb/hmp.sock "$@"
