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


settings = _Settings()
