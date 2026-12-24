"""The commands that tidy what the memory holds, each a dry run until it is told to write."""

from nora.app import end_situations_cli, join_matters_cli, revise_cli

COMMANDS = (revise_cli, end_situations_cli, join_matters_cli)
