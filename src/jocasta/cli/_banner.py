"""Startup banner — OpenJocasta wordmark + tagline."""

from __future__ import annotations

_WORDMARK = (
    "      _                     _        ",
    "     | | ___   ___ __ _ ___| |_ __ _ ",
    "  _  | |/ _ \\ / __/ _` / __| __/ _` |",
    " | |_| | (_) | (_| (_| \\__ \\ || (_| |",
    "  \\___/ \\___/ \\___\\__,_|___/\\__\\__,_|",
)

_TAGLINE = "OpenJocasta — Local-First Personal AI"


def print_banner(quiet: bool = False) -> None:
    """Print the OpenJocasta startup banner. No-op when quiet."""
    if quiet:
        return
    try:
        from rich.console import Console

        console = Console()
        for line in _WORDMARK:
            console.print(line, style="bold bright_blue", highlight=False, markup=False)
        console.print(f"   {_TAGLINE}", style="cyan", highlight=False, markup=False)
        console.print()
    except ImportError:
        for line in _WORDMARK:
            print(line)
        print(f"   {_TAGLINE}")
        print()
