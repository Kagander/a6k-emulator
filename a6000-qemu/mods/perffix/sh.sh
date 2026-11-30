#!/bin/bash
exec python3 -I /Users/kmdr/Documents/a6k-emulator/a6000-qemu/tools/a6kshell.py --port 46310 --timeout 60 "$@"
