"""Require a marked local database and broker before fault-test processes start."""
import os
import re
from urllib.parse import urlsplit

import psycopg
from redis import Redis
from sqlalchemy.engine import make_url

def require(condition):
    if not condition:
        raise RuntimeError('unsafe recovery test target')

def guard():
    # The dispatcher consumes the P17 variables; validate the exact same targets
    # that downstream code will use before opening either connection.
    require(os.environ.get('P17_DATABASE_URL') == os.environ.get('DATABASE_URL'))
    require(os.environ.get('P17_REDIS_URL') == os.environ.get('REDIS_URL'))
    if 'RECOVERY_QUEUE' in os.environ:
        require(os.environ['RECOVERY_QUEUE'] == os.environ.get('P17_QUEUE'))
    db = make_url(os.environ['DATABASE_URL'])
    broker = urlsplit(os.environ['REDIS_URL'])
    marker = os.environ['P17_MARKER']
    require(os.environ.get('APP_ENV') == 'test' and os.environ.get('P17_RUN') == '1')
    require(re.fullmatch(r'[0-9a-f]{64}', marker))
    require(db.drivername == 'postgresql+psycopg' and db.host == '127.0.0.1' and db.port not in (None, 5432))
    require(db.username == 'p17_admin' and db.password and re.fullmatch(r'repopilot_p17_[0-9a-f]{16}', db.database or ''))
    require(broker.scheme == 'redis' and broker.hostname == '127.0.0.1' and broker.port not in (None, 6379))
    require(broker.password and broker.path == '/0' and not broker.query and not broker.fragment)
    require(re.fullmatch(r'p17_race_[0-9a-f]{32}', os.environ['P17_QUEUE']))
    with psycopg.connect(host=db.host, port=db.port, user=db.username, password=db.password,
                         dbname=db.database, connect_timeout=2) as conn:
        actual = conn.execute("select current_database(),current_user,shobj_description(oid,'pg_database') from pg_database where datname=current_database()").fetchone()
        require(actual == (db.database, db.username, 'p17:' + marker))
    redis = Redis.from_url(os.environ['REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
    try:
        require(redis.get('p17:disposable-marker') == marker.encode())
    finally:
        redis.close()
