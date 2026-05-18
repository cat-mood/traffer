import os
import re
from pathlib import Path

_TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class _Settings:
    def _table_name(self, env_var: str, default: str) -> str:
        value = os.environ.get(env_var, default)
        if not _TABLE_NAME_RE.fullmatch(value):
            raise ValueError(
                f"{env_var} must be a valid PostgreSQL identifier, got '{value}'."
            )
        return value

    @property
    def valhalla_config(self) -> str:
        value = os.environ.get("VALHALLA_CONFIG", "valhalla.json")
        if not os.path.isfile(value):
            raise FileNotFoundError(
                f"Valhalla config not found at '{value}'. "
                "Set VALHALLA_CONFIG env var to a valid path."
            )
        return value

    @property
    def valhalla_bindings_dir(self) -> str:
        return os.environ.get(
            "VALHALLA_BINDINGS_DIR",
            str(Path(__file__).resolve().parent.parent / "build" / "valhalla" / "src" / "bindings" / "python"),
        )

    @property
    def host(self) -> str:
        return os.environ.get("HOST", "0.0.0.0")

    @property
    def port(self) -> int:
        return int(os.environ.get("PORT", "8002"))

    @property
    def postgres_host(self) -> str:
        return os.environ.get("POSTGRES_HOST", "postgres")

    @property
    def postgres_port(self) -> int:
        return int(os.environ.get("POSTGRES_PORT", "5432"))

    @property
    def postgres_db(self) -> str:
        return os.environ.get("POSTGRES_DB", "traffer")

    @property
    def postgres_user(self) -> str:
        return os.environ.get("POSTGRES_USER", "traffer")

    @property
    def postgres_password(self) -> str:
        return os.environ.get("POSTGRES_PASSWORD", "traffer")

    @property
    def postgres_dsn(self) -> str:
        return (
            f"dbname={self.postgres_db} "
            f"user={self.postgres_user} "
            f"password={self.postgres_password} "
            f"host={self.postgres_host} "
            f"port={self.postgres_port}"
        )

    @property
    def postgres_upsert_table(self) -> str:
        return self._table_name("TRACK_EDGES_UPSERT_TABLE", "track_edges")

    @property
    def postgres_stats_table(self) -> str:
        return self._table_name("TRACK_EDGES_STATS_TABLE", self.postgres_upsert_table)

    @property
    def kafka_bootstrap_servers(self) -> str:
        return os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")

    @property
    def kafka_tracks_topic(self) -> str:
        return os.environ.get("KAFKA_TRACKS_TOPIC", "tracks")

    @property
    def kafka_consumer_group(self) -> str:
        return os.environ.get("KAFKA_CONSUMER_GROUP", "traffer-track-worker")

    @property
    def kafka_connect_retries(self) -> int:
        return int(os.environ.get("KAFKA_CONNECT_RETRIES", "30"))

    @property
    def kafka_connect_retry_delay_seconds(self) -> float:
        return float(os.environ.get("KAFKA_CONNECT_RETRY_DELAY_SECONDS", "1"))

    @property
    def worker_retry_delay_seconds(self) -> float:
        return float(os.environ.get("WORKER_RETRY_DELAY_SECONDS", "5"))


settings = _Settings()
