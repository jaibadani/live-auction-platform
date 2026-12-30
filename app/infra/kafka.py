"""Kafka connections and topics."""

import json

from confluent_kafka import KafkaError, KafkaException, Message
from confluent_kafka.admin import AdminClient, NewTopic

from app.infra.settings import get_settings

PARTITIONS = 12


def name(base: str) -> str:
    """The real name of a topic, group or transaction."""
    return get_settings().kafka_prefix + base


def dead_letter(topic: str, group: str) -> str:
    """Each group has its own dead-letter topic, so replaying it affects only that group."""
    return f"{topic}.{group}.dlq"


def config(**extra) -> dict:
    return {
        "bootstrap.servers": get_settings().kafka_bootstrap,
        "log_level": 3,
        **{key.replace("_", "."): value for key, value in extra.items()},
    }


def ensure_topics(*topics: str, partitions: int = PARTITIONS) -> None:
    """Create topics that do not exist. Existing ones are left as they are."""
    admin = AdminClient(config())
    wanted = [NewTopic(name(t), num_partitions=partitions, replication_factor=-1) for t in topics]
    for future in admin.create_topics(wanted).values():
        try:
            future.result(30)
        except KafkaException as exc:
            if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise


def headers(message: Message) -> dict[str, str]:
    return {key: (value or b"").decode() for key, value in message.headers() or []}


def encode(value: dict) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()
