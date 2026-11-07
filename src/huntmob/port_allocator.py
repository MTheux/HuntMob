"""Fail-closed TCP port allocation so HuntMob labs coexist instead of colliding.

Inspired by simlock (ADR 0001): never assume a port is free. Before handing a
port to a new lab we probe loopback and also honour the ports already reserved
by known labs, so two labs never land on the same emulator console (the 5556 /
Apple-Silicon gotcha that made the port-owner reconciler kill the neighbour) or
the same Frida forward channel (27052). A lab keeps its allocated ports in its
record, so a resume reuses the same ports instead of racing for new ones.
"""
from __future__ import annotations

import socket
from typing import Callable, Iterable

# Emulator consoles are even ports; the emulator claims console+1 for its adb
# line, so we step by 2 and stay inside the 5554-5682 console window the
# AndroidWorker validates against.
CONSOLE_PORTS = tuple(range(5558, 5682, 2))
# One Frida forward channel on the host per concurrent lab.
FORWARD_PORTS = tuple(range(27060, 27121))


class NoFreePortError(RuntimeError):
    """Every candidate port is taken; an idle lab has to be closed first."""

    def __init__(self, kind: str) -> None:
        super().__init__(f"Sem porta livre para {kind}: feche um laboratório ocioso.")
        self.kind = kind


def is_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    """True when something accepts a loopback connection on ``port`` right now.

    A refused or failed connection means nothing is serving the port. Short by
    design: loopback either answers almost at once or never will, mirroring
    simlock's tcp-probe."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def allocate_console_port(
    reserved: Iterable[int] = (), probe: Callable[[int], bool] = is_listening
) -> int:
    """First even console port no known lab reserves and nothing is serving.

    Both ``port`` and ``port + 1`` (the emulator's own adb line) are checked
    against the probe and the reserved set, so a half-booted neighbour that has
    claimed a console but is not yet listening is never stepped on."""
    taken = set(reserved)
    for port in CONSOLE_PORTS:
        if port in taken or (port + 1) in taken:
            continue
        if probe(port) or probe(port + 1):
            continue
        return port
    raise NoFreePortError("console do emulador")


def allocate_forward_port(
    reserved: Iterable[int] = (), probe: Callable[[int], bool] = is_listening
) -> int:
    """First Frida forward port no known lab reserves and nothing is serving."""
    taken = set(reserved)
    for port in FORWARD_PORTS:
        if port in taken:
            continue
        if probe(port):
            continue
        return port
    raise NoFreePortError("canal Frida")
