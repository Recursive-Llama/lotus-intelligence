"""Run the included unit suites with network connections disabled."""
import socket
import pytest

def denied(*args, **kwargs):
    raise RuntimeError("network disabled for portfolio tests")

socket.socket.connect = denied
socket.create_connection = denied
raise SystemExit(pytest.main(["-q", "tests"]))
