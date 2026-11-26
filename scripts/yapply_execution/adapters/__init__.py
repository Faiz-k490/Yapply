"""Trusted portal adapters; selection is constrained by destination and environment."""
from typing import Protocol
from urllib.parse import urlsplit
from ..state import ExecutionError


class Adapter(Protocol):
    allowed_hosts: set[str]
    def startup(self): ...
    def check_identity(self): ...
    def execute(self, request: dict) -> dict: ...
    def route_request(self, route): ...


def select_adapter(page, options):
    u = urlsplit(options['origin'])
    if (options.get('packet') or {}).get('environment') == 'live':
        from .greenhouse import GreenhouseAdapter
        if u.scheme != 'https' or u.hostname not in GreenhouseAdapter.board_hosts:
            raise ExecutionError('unsupported_live_destination')
        return GreenhouseAdapter(page, options)
    if u.scheme != 'http' or u.hostname != '127.0.0.1' or not u.port or u.path:
        raise ExecutionError('synthetic_origin_required')
    from .synthetic import SyntheticAdapter
    return SyntheticAdapter(page, options)
