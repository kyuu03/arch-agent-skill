# -*- coding: utf-8 -*-
"""漫步点评平台启动器：已在运行就直接开浏览器，没运行则后台启动再打开。"""
import hashlib
import json
import socket
import subprocess
import sys
import time
import webbrowser
from urllib.request import ProxyHandler, build_opener
from pathlib import Path

HERE = Path(__file__).resolve().parent
CREATE_NO_WINDOW = 0x08000000


def config():
    try:
        return json.loads((HERE / 'platform.config.json').read_text('utf-8-sig'))
    except (OSError, ValueError):
        return {}


PORT = int((config().get('platform') or {}).get('port') or 8790)
URL = f'http://127.0.0.1:{PORT}/'
INSTANCE = hashlib.sha256(str(HERE).casefold().encode()).hexdigest()
LOCAL_HTTP = build_opener(ProxyHandler({}))


def busy():
    with socket.socket() as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(('127.0.0.1', PORT)) == 0


def open_platform():
    try:
        with LOCAL_HTTP.open(URL + 'api/platform', timeout=1) as response:
            identity = json.load(response)
    except (OSError, ValueError):
        identity = {}
    if identity.get('instance') != INSTANCE:
        raise SystemExit('端口已被其他服务占用。请修改 walk/platform.config.json 的 platform.port。')
    webbrowser.open(URL)


def main():
    if busy():
        open_platform()
        return
    pythonw = Path(sys.executable).with_name('pythonw.exe')
    exe = pythonw if pythonw.is_file() else Path(sys.executable)
    process = subprocess.Popen([str(exe), str(HERE / 'server.py'), '--port', str(PORT)],
                               cwd=str(HERE), creationflags=CREATE_NO_WINDOW)
    for _ in range(60):
        time.sleep(0.25)
        if busy():
            open_platform()
            return
        if process.poll() is not None:
            break
    raise SystemExit('漫步点评启动失败。可在 walk 目录运行 py -3 server.py 查看报错。')


if __name__ == '__main__':
    main()
