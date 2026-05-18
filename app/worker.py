import asyncio
import logging
from typing import Any

from aiokafka import AIOKafkaConsumer

from .config import settings
from .kafka import create_track_consumer, decode_json_message
from .storage import TrackEdgeStorage
from .track_processing import create_valhalla_actor, process_track

_LOG = logging.getLogger(__name__)


async def _start_consumer() -> AIOKafkaConsumer:
    last_error: Exception | None = None
    for attempt in range(1, settings.kafka_connect_retries + 1):
        consumer = create_track_consumer(settings)
        try:
            await consumer.start()
            return consumer
        except Exception as exc:
            last_error = exc
            _LOG.warning(
                "Kafka consumer start failed (%s/%s): %s",
                attempt,
                settings.kafka_connect_retries,
                exc,
            )
            try:
                await consumer.stop()
            except Exception:
                _LOG.debug("Kafka consumer cleanup after failed start also failed", exc_info=True)
            await asyncio.sleep(settings.kafka_connect_retry_delay_seconds)
    raise RuntimeError(f"Kafka consumer init failed: {last_error}")


def _describe_message(message: Any) -> str:
    return f"topic={message.topic} partition={message.partition} offset={message.offset}"


async def _process_message(
    consumer: AIOKafkaConsumer,
    actor: Any,
    storage: TrackEdgeStorage,
    message: Any,
) -> None:
    description = _describe_message(message)
    try:
        request_body = decode_json_message(message.value)
    except Exception:
        _LOG.exception("Skipping invalid JSON message from Kafka (%s)", description)
        await consumer.commit()
        return

    while True:
        try:
            result = process_track(actor, storage, request_body)
            await consumer.commit()
            _LOG.info("Processed track from Kafka (%s): %s", description, result)
            return
        except Exception:
            _LOG.exception(
                "Track processing failed (%s); retrying in %.1f seconds",
                description,
                settings.worker_retry_delay_seconds,
            )
            await asyncio.sleep(settings.worker_retry_delay_seconds)


async def run_worker() -> None:
    logging.basicConfig(level=logging.INFO)
    actor = create_valhalla_actor(settings.valhalla_config, settings.valhalla_bindings_dir)
    storage = TrackEdgeStorage.from_settings(settings)
    consumer = await _start_consumer()
    _LOG.info(
        "Track worker started: topic=%s group=%s",
        settings.kafka_tracks_topic,
        settings.kafka_consumer_group,
    )
    try:
        async for message in consumer:
            await _process_message(consumer, actor, storage, message)
    finally:
        await consumer.stop()


if __name__ == "__main__":
    asyncio.run(run_worker())
