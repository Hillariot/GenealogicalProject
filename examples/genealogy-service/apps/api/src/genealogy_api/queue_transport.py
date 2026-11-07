from typing import Protocol

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from rq import Queue
from rq.serializers import JSONSerializer


class QueueTransport(Protocol):
    def publish(self, delivery_id: str, serial: int) -> None: ...


def redis_connection(settings, *, worker=False):
    return Redis.from_url(
        str(settings.redis_url),
        protocol=2,
        socket_timeout=settings.worker_job_timeout_seconds + 130
        if worker
        else settings.queue_socket_timeout_seconds,
        socket_connect_timeout=settings.queue_socket_timeout_seconds,
        retry=Retry(NoBackoff(), 0),
    )


class RQTransport:
    def __init__(self, settings, connection=None):
        self.settings = settings
        self.connection = connection if connection is not None else redis_connection(settings)
        self.queue = Queue(
            settings.queue_name, connection=self.connection, serializer=JSONSerializer
        )

    def publish(self, delivery_id: str, serial: int) -> None:
        self.queue.enqueue_call(
            "genealogy_api.worker.execute_delivery",
            args=(delivery_id,),
            job_id=f"{delivery_id}_{serial}",
            timeout=self.settings.worker_job_timeout_seconds,
            ttl=self.settings.queue_message_ttl_seconds,
            result_ttl=60,
            failure_ttl=60,
            description="Platform delivery",
            retry=None,
        )

    def close(self):
        self.connection.close()
