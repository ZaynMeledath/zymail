from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from .ai import Draft, Usage

console = Console(markup=False, highlight=False)


def show(message: str, style: str = "cyan") -> None:
    console.print(Text(message, style=style))


def preview(
    recipient: str, site: str, filename: str, draft: Draft, usage: Usage
) -> None:
    text = Text()
    for label, value in [
        ("To", recipient),
        ("Company", draft.company + " · " + site),
        ("Attachment", filename),
        ("Subject", draft.subject),
    ]:
        text.append(label + "  ", style="bold cyan")
        text.append(value + "\n")
    text.append("\n" + draft.body + "\n\n")
    text.append("Research sources\n", "bold cyan")
    text.append("\n".join(draft.sources), "dim")
    cost = f" · ≈ ${usage.cost:.4f}" if usage.cost is not None else ""
    console.print(
        Panel(text, title="ZyMail  /  Preview", border_style="cyan", padding=(1, 2))
    )
    show(
        f"{usage.inputs:,} input · {usage.outputs:,} output tokens · {usage.searches} web calls{cost}",
        "dim",
    )
