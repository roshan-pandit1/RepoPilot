"""Restrict opt-in recovery subprocesses to their two local test ports."""

from pathlib import Path
import sys
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


def recovery_command(argv, env):
    if (sys.platform != 'darwin' or not Path('/usr/bin/sandbox-exec').is_file()
            or env.get('APP_ENV') != 'test'
            or env.get('P17_DATABASE_URL') != env.get('DATABASE_URL')
            or env.get('P17_REDIS_URL') != env.get('REDIS_URL')):
        raise RuntimeError('phase2d_recovery_sandbox_unavailable')
    db = make_url(env['DATABASE_URL'])
    broker = urlsplit(env['REDIS_URL'])
    ports = (db.port, broker.port)
    if (db.host != '127.0.0.1' or broker.hostname != '127.0.0.1'
            or any(type(port) is not int or port <= 1024 or port >= 65536 for port in ports)
            or ports[0] == ports[1] or ports[0] == 5432 or ports[1] == 6379):
        raise RuntimeError('phase2d_recovery_sandbox_unavailable')
    profile = ('(version 1)(allow default)(deny network-outbound)'
               f'(allow network-outbound (remote ip "localhost:{ports[0]}")'
               f' (remote ip "localhost:{ports[1]}"))')
    return ['/usr/bin/sandbox-exec', '-p', profile, *argv]
