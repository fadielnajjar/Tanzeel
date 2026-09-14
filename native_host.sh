#!/bin/bash
cd "$(dirname "$0")"
if [ -x /opt/homebrew/bin/python3 ]; then
    exec /opt/homebrew/bin/python3 native_host.py
else
    exec /usr/bin/python3 native_host.py
fi
