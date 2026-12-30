"""Helpers for tests that read real Kafka topics."""

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable

from confluent_kafka import Consumer, TopicPartition

from app.infra import kafka


def read_all(topic: str) -> list[dict]:
    """Every committed message in a topic, partition by partition, in order."""
    consumer = Consumer(
        kafka.config(
            group_id=kafka.name("test-reader"),
            enable_auto_commit=False,
            isolation_level="read_committed",
            enable_partition_eof=True,
        )
    )
    partitions = consumer.list_topics(kafka.name(topic), 10).topics[kafka.name(topic)].partitions
    consumer.assign([TopicPartition(kafka.name(topic), number, 0) for number in partitions])
    found, finished = [], set()
    while len(finished) < len(partitions):
        message = consumer.poll(10)
        assert message is not None, "timed out while reading"
        if message.error():
            finished.add(message.partition())
        else:
            found.append(
                json.loads(message.value())
                | {"key": message.key(), "headers": kafka.headers(message)}
            )
    consumer.close()
    return found


def eventually(check: Callable[[], bool], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "the condition did not become true in time"
        time.sleep(0.05)


def start_worker(module: str, **env: str) -> subprocess.Popen:
    """Start a worker in its own process, with the settings of this test session."""
    return subprocess.Popen([sys.executable, "-m", f"app.workers.{module}"], env=os.environ | env)
