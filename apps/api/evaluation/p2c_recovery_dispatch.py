import os
import time
from pathlib import Path
from celery import Celery
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from evaluation.p2c_recovery_guard import guard
guard()
from app.workers.dispatcher import dispatch_once  # noqa: E402

factory = sessionmaker(create_engine(os.environ['P17_DATABASE_URL']), expire_on_commit=False)
sender = Celery('fault-sender', broker=os.environ['P17_REDIS_URL'])
def publish(job_id):
    sender.send_task('investigate_issue', args=[job_id], task_id=job_id, queue=os.environ['RECOVERY_QUEUE'], retry=False)
    Path(os.environ['RECOVERY_SIGNAL']).touch(mode=0o600)
    while True:
        time.sleep(1)

dispatch_once(factory, lambda _: None, lambda _: None, lambda _: None, lambda _: None, publish)
