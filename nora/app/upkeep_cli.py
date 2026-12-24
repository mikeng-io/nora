"""The commands that tidy what the memory holds, each a dry run until it is told to write."""

from nora.app import (
    clean_notes_cli,
    date_plans_cli,
    end_situations_cli,
    join_matters_cli,
    revise_cli,
)

COMMANDS = (clean_notes_cli, revise_cli, date_plans_cli, end_situations_cli, join_matters_cli)
