import json
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer


def _json_serializer(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def decode_json_message(value: bytes) -> Any:
    return json.loads(value.decode("utf-8"))


def create_track_producer(settings: Any) -> AIOKafkaProducer:
    return AIOKafkaProducer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        value_serializer=_json_serializer,
    )


def create_track_consumer(settings: Any) -> AIOKafkaConsumer:
    return AIOKafkaConsumer(
        settings.kafka_tracks_topic,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id=settings.kafka_consumer_group,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
