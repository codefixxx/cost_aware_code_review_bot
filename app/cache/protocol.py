from typing import Protocol


class RedisClientProtocol(Protocol):
    """Minimal Redis client interface satisfied by redis.Redis and in-memory test doubles."""

    def get(self, key: str) -> str | bytes | None:
        ...

    def set(
        self,
        key: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | str | bytes | None:
        ...

    def delete(self, *keys: str) -> int:
        ...

    def incrby(self, key: str, amount: int = 1) -> int:
        ...

    def expire(self, key: str, seconds: int) -> bool:
        ...
