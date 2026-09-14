#!/bin/bash
cd "$(dirname "$0")"
if [ -x /opt/homebrew/bin/python3 ]; then
    /opt/homebrew/bin/python3 subtitle_downloader.py
else
    /usr/bin/python3 subtitle_downloader.py
fi
