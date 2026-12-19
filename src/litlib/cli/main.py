# Auto-exported by litlib from litlib.cli.main — do not edit by hand

from __future__ import annotations

import argparse
import sys

def main(argv: list[str] | None = None) -> int:
    """
    The `litlib` command. Each subcommand only passes its arguments on to the function of the same name, so whatever it does can also be done from a cell.

    ### Inputs
    - `argv: list[str] | None = None` — the arguments, without the program name; defaults to the command line.

    ### Output
    - `int` — the exit code: 0 for success, 1 if it was refused.
    """
    parser = argparse.ArgumentParser(prog='litlib', description='Build a library of small notebooks from inside one dialog.')
    commands = parser.add_subparsers(dest='command', required=True)
    init_args = commands.add_parser('init', help='start a workspace: create notebooks/ and CRAFT.ipynb')
    init_args.add_argument('dir', nargs='?', default='.', help='top folder of the project (default: the current one)')
    publish_args = commands.add_parser('publish', help='check, export and package the workspace; nothing leaves this computer')
    docs_args = commands.add_parser('docs', help='write the documentation to ship/, for fastship')
    for command in (publish_args, docs_args):
        command.add_argument('dir', nargs='?', help='workspace (default: the nearest folder upward with notebooks/)')
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
    code = 0
    if args.command == 'init':
        created = init(args.dir)
        for path in created:
            print(f"Created {path}")
        if not created:
            print("Nothing to create: this is a workspace already")
    else:
        try:
            if args.command == 'publish':
                publish(args.dir)
            else:
                docs(args.dir)
        except (ValueError, OSError, ImportError) as e:
            print(e, file=sys.stderr)
            code = 1
    return code

# Imported last, so that notebooks can call each other in any direction
from ..docs import docs  # noqa: E402
from ..init import init  # noqa: E402
from ..publish import publish  # noqa: E402

__all__ = ['main']
