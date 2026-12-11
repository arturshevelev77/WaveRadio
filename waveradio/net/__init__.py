"""Сеть: HTTP-клиент и автоматическое подключение к серверу."""
from .client import ServerClient, normalize_url
from .connection import ConnectionManager

__all__ = ["ServerClient", "normalize_url", "ConnectionManager"]
