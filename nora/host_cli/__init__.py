"""Nora's commands for the computer she runs on: set her up, start, stop and look after her with
Docker Compose. It imports nothing of Nora's, so it can be installed without her."""

from .main import add_host_subcommands as add_host_subcommands
from .main import main as main
