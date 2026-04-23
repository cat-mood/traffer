import os


class _Settings:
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


settings = _Settings()
