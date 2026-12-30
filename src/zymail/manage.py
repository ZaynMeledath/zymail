from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path

import typer
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import google_auth, templates
from .ai import Model
from .catalog import catalog, validate
from .config import Problem, Rates, Settings, address, cv_file, directory, load, write
from .delivery import outlook_login
from .history import History
from .providers import ADAPTERS, api_errors, connect, provider_name, remember, saved
from .secrets import account, secret
from .ui import console, show

auth = typer.Typer(help="Manage Google sign-in for Gmail.", no_args_is_help=True)
config = typer.Typer(help="Manage the global profile.", no_args_is_help=True)
template = typer.Typer(help="Manage your default template.", no_args_is_help=True)


def ask(
    label: str, default: str | None = None, choices: list[str] | None = None
) -> str:
    return Prompt.ask(
        label,
        default=default if default is not None else ...,
        choices=choices,
        console=console,
    ).strip()


def credential(label: str) -> str:
    import sys

    if not sys.stdin.isatty():
        raise Problem(
            "Run this command from an interactive terminal for secure credential entry."
        )
    value = Prompt.ask(label, password=True, console=console).strip()
    if not value:
        raise Problem("A credential is required.")
    return value


def existing(root: Path) -> Settings | None:
    return load(root) if (root / "config.json").exists() else None


def client_path(root: Path, profile: Settings | None) -> Path:
    override = os.getenv("ZYMAIL_GOOGLE_CLIENT_FILE")
    if override:
        return Path(override).expanduser().absolute()
    if profile and profile.google_client_file:
        return profile.google_client_file
    legacy = root / "google-client.json"
    return legacy if legacy.is_file() else root / "credentials.json"


def prompted_path(value: str) -> Path:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    path = Path(value).expanduser()
    # macOS terminals escape spaces when a file is dragged into a prompt.
    if os.name == "posix" and r"\ " in value and not path.exists():
        path = Path(value.replace(r"\ ", " ")).expanduser()
    return path.absolute()


def ask_client(root: Path, profile: Settings | None) -> Path:
    value = ask(
        "Google Desktop app credentials.json path", str(client_path(root, profile))
    )
    return prompted_path(value)


@auth.command()
def login(
    credentials: Path | None = typer.Option(
        None, "--credentials", help="Google Desktop app JSON path."
    ),
) -> None:
    """Use the selected Google account as the Gmail sender."""
    root = directory()
    profile = existing(root)
    if profile and profile.provider != "gmail":
        raise Problem(
            "Your profile uses another provider. Run zymail setup to switch to Gmail."
        )
    path = credentials or client_path(root, profile)
    if not credentials and not path.is_file():
        path = ask_client(root, profile)
    path = path.expanduser().absolute()
    email = google_auth.login(path)
    if profile:
        secret(account(profile), "")  # Remove any pre-OAuth credential.
        profile.sender = email
        profile.google_client_file = path
        write(root / "config.json", profile.model_dump_json(indent=2))
    show(f"Gmail authorized. Configured sender is {email}.", "green")
    if not profile:
        show("Run zymail setup to configure your sending profile.")


@auth.command()
def status() -> None:
    """Check the Gmail authorization online and show the configured sender."""
    tokens = google_auth.cached()
    if not tokens:
        show("Gmail signed out. Run zymail auth login.")
        return
    profile = existing(directory())
    if profile and (
        profile.provider != "gmail"
        or profile.sender.casefold() != tokens.email.casefold()
    ):
        raise Problem("Gmail connection does not match the profile. Run zymail setup.")
    google_auth.access_token(tokens.email, force=True)
    show(f"Gmail authorized. Configured sender is {tokens.email}.", "green")


@auth.command()
def logout() -> None:
    """Revoke Google access and clear local Gmail credentials."""
    try:
        google_auth.logout()
    finally:
        profile = existing(directory())
        if profile and profile.provider == "gmail":
            secret(account(profile), "")
    show("Gmail signed out.")


provider_app = typer.Typer(help="Choose your AI provider.", no_args_is_help=True)
model_app = typer.Typer(help="Choose a model.", no_args_is_help=True)
models_app = typer.Typer(help="Browse available models.", no_args_is_help=True)


def available(root: Path, name: str, key: str, refresh: bool = False) -> list[Model]:
    with api_errors(name), closing(connect(name, key)) as api:
        items = catalog(root, name, key, api, refresh=refresh)
    if not items:
        raise Problem(
            "No text models available. Check access or run zymail provider select."
        )
    return items


def display_models(items: list[Model], current: str) -> None:
    table = Table(title="Text models  ·  * selected")
    for field in ("#", "Name", "ID", "Web"):
        table.add_column(field)
    for index, item in enumerate(items, 1):
        table.add_row(
            str(index),
            ("* " if item.id == current else "") + item.name,
            item.id,
            {True: "yes", False: "no", None: "unknown"}[item.web],
        )
    console.print(table)


def choose(items: list[Model], current: str) -> str:
    choices = [m for m in items if m.web is not False]
    if not choices:
        raise Problem(
            "No models with web research available. Try zymail provider select."
        )
    if current and not any(m.id == current for m in choices):
        show("Saved model unavailable. Choose a replacement.", "yellow")
    matches = choices
    while True:
        display_models(matches, current)
        default = next(
            (str(i) for i, m in enumerate(matches, 1) if m.id == current), None
        )
        value = ask("Select number or ID, search by name, or * to reset", default)
        if value.isdecimal() and len(value) < 10 and 1 <= int(value) <= len(matches):
            return matches[int(value) - 1].id
        if any(m.id == value for m in choices):
            return value
        filtered = [
            m
            for m in choices
            if value == "*" or value.casefold() in f"{m.name} {m.id}".casefold()
        ]
        if filtered:
            matches = filtered
        else:
            show("No matching models. Try another search.", "yellow")


def choose_provider(
    root: Path, old: Settings | None, new_key: bool = False
) -> tuple[str, str, str]:
    name = ask("AI provider", old.ai_provider if old else "openai", list(ADAPTERS))
    name = provider_name(name)
    key = "" if new_key or not old else secret(name, required=False)
    key = key or credential(ADAPTERS[name].label + " API key")
    selected = choose(available(root, name, key, True), saved(old, name) if old else "")
    return name, key, selected


@provider_app.command("select")
def select_provider(
    new_key: bool = typer.Option(
        False, "--new-key", help="Replace the stored API key."
    ),
) -> None:
    """Switch AI provider and select a model."""
    root = directory()
    profile = load(root)
    name, key, selected = choose_provider(root, profile, new_key)
    remember(profile, name, selected)
    secret(name, key)
    write(root / "config.json", profile.model_dump_json(indent=2))
    show(f"Selected {name} / {selected}.")


def active(root: Path) -> tuple[Settings, str, str]:
    profile = load(root)
    name = provider_name(profile.ai_provider)
    key = secret(name, required=False)
    if not key:
        raise Problem("Missing AI key. Run zymail provider select.")
    return profile, name, key


@model_app.command("select")
def select_model() -> None:
    """Search and select a model for the current AI provider."""
    root = directory()
    profile, name, key = active(root)
    profile.model = choose(available(root, name, key), profile.model)
    write(root / "config.json", profile.model_dump_json(indent=2))
    show(f"Selected {name} / {profile.model}.")


def browse(refresh: bool) -> None:
    root = directory()
    profile, name, key = active(root)
    items = available(root, name, key, refresh)
    show(ADAPTERS[name].label)
    display_models(items, profile.model)
    if not any(m.id == profile.model and m.web is not False for m in items):
        show("Saved model unavailable for research. Run zymail model select.", "yellow")


@models_app.command("list")
def list_models() -> None:
    """Show available models and reported web support."""
    browse(False)


@models_app.command("refresh")
def refresh_models() -> None:
    """Reload the model list from the provider."""
    browse(True)


def setup() -> None:
    """Create or replace your global profile and keychain credentials."""
    root = directory()
    path = root / "template.txt"
    old = existing(root)
    show("ZyMail  /  Account", "bold cyan")
    ai_name, key, model = choose_provider(root, old, new_key=True)
    name = ask("Sender name", old.name if old else None)
    provider = ask(
        "Mail provider",
        old.provider if old else "gmail",
        ["gmail", "outlook", "custom"],
    )
    if provider != "gmail":
        sender = address(ask("Sender email", old.sender if old else None))
    options = {}
    if provider == "gmail":
        options["google_client_file"] = ask_client(root, old)
        google_auth.desktop_client(options["google_client_file"])
    elif provider == "custom":
        options["host"] = ask("SMTP host")
        options["security"] = ask("Transport", "starttls", ["starttls", "ssl"])
        options["port"] = ask("Port", "465" if options["security"] == "ssl" else "587")
        options["username"] = ask("SMTP username", sender)
    elif provider == "outlook":
        options["client_id"] = ask("Entra desktop application client ID")
        options["tenant"] = ask("Tenant ID or domain", "common")
    cv = cv_file(prompted_path(ask("CV path", str(old.cv) if old else None)))
    show("ZyMail  /  Writing preferences", "bold cyan")
    choices = ["edit", "import"] + (["keep"] if path.exists() else [])
    mode = ask("Template", "keep" if path.exists() else "edit", choices)
    if mode == "import":
        content = templates.read(prompted_path(ask("Template file")), cv)
    else:
        content = templates.read(path, cv) if path.exists() else ""
        if mode == "edit":
            content = templates.edit(content)
    instructions = ask(
        "Additional AI instructions (optional)", old.instructions if old else ""
    )
    signature = ask(r"Signature (use \n for line breaks, blank to omit)").replace(
        "\\n", "\n"
    )
    if provider == "gmail":
        sender = google_auth.login(options["google_client_file"])
        show(f"Gmail connected as {sender}.", "green")
    profile = Settings(
        name=name,
        sender=sender,
        ai_provider=old.ai_provider if old else ai_name,
        model=old.model if old else "",
        saved_models=old.saved_models if old else {},
        rates=old.rates if old else {},
        provider=provider,
        cv=cv,
        instructions=instructions,
        signature=signature,
        **options,
    )
    if provider == "outlook":
        show("Sign in to Outlook in your browser.")
        try:
            outlook_login(profile, True)
        except Exception:  # noqa: BLE001 - provider exceptions can contain credentials
            raise Problem(
                "Outlook sign-in or cache storage failed. Check registration and keychain."
            ) from None
    elif provider == "custom":
        profile.check_smtp()
        secret(account(profile), credential("SMTP password"))
    remember(profile, ai_name, model)
    secret(ai_name, key)
    write(path, content)
    write(root / "config.json", profile.model_dump_json(indent=2))
    if old and (old.provider == "gmail" or account(old) != account(profile)):
        secret(account(old), "")
    if provider != "gmail" and (not old or old.provider == "gmail"):
        google_auth.logout()
    show(f"Profile saved in {root}", "green")


@config.command("list")
def listing() -> None:
    """Show non-sensitive settings."""
    root = directory()
    table = Table(title=str(root))
    table.add_column("Setting", style="cyan")
    table.add_column("Value")
    for k, v in load(root).model_dump().items():
        if v is not None and v != "":
            table.add_row(k, str(v))
    console.print(table)


@config.command("set")
def setting(key: str, value: str) -> None:
    """Set cv, model, rates, name, instructions or signature."""
    root = directory()
    profile = load(root)
    data = profile.model_dump()
    if key == "rates":
        if not profile.model:
            raise Problem("Select a model with zymail model select first.")
        rates = profile.rates.setdefault(profile.ai_provider, {})
        if value == "off":
            rates.pop(profile.model, None)
        else:
            fields = value.split(",")
            if len(fields) != 4:
                raise Problem(
                    "Enter USD rates for input,cached,output per million tokens and per web call."
                )
            rates[profile.model] = Rates(
                input=fields[0], cached=fields[1], output=fields[2], web=fields[3]
            )
        write(root / "config.json", profile.model_dump_json(indent=2))
        show("Model pricing updated.", "green")
        return
    if key not in ("cv", "model", "name", "instructions", "signature"):
        raise Problem(
            "Unknown or account-specific setting. Use setup to change accounts."
        )
    if key == "model":
        _, name, token = active(root)
        validate(available(root, name, token, True), value.strip())
    data[key] = cv_file(Path(value)) if key == "cv" else value
    profile = Settings.model_validate(data)
    write(root / "config.json", profile.model_dump_json(indent=2))
    show("Profile updated.", "green")


@config.command()
def reset() -> None:
    """Remove profile, credentials and template. Preserve history."""
    root = directory()
    if Confirm.ask(
        "Remove profile, credentials and template? History will remain", default=False
    ):
        google_auth.logout()
        if (root / "config.json").exists():
            secret(account(load(root)), "")
        for name in ADAPTERS:
            secret(name, "")
            (root / f"models-{name}.json").unlink(missing_ok=True)
        for name in ("config.json", "template.txt"):
            (root / name).unlink(missing_ok=True)
        show("Profile reset.")


@template.command("show")
def display() -> None:
    """Print the global template."""
    show(templates.read(directory() / "template.txt"), "default")


@template.command("set")
def replace(file: Path) -> None:
    """Import a UTF-8 text file."""
    root = directory()
    exclude = [load(root).cv] if (root / "config.json").exists() else []
    write(root / "template.txt", templates.read(file, *exclude))
    show("Template saved.", "green")


@template.command("edit")
def update() -> None:
    """Open the default template in your editor."""
    path = directory() / "template.txt"
    write(path, templates.edit(templates.read(path) if path.exists() else ""))
    show("Template saved.", "green")


def history(
    limit: int = typer.Option(10, min=1),
    search: str = "",
    release: int | None = typer.Option(
        None, min=1, help="Mark an interrupted submission ID as unknown."
    ),
) -> None:
    """List recent attempts, optionally filtering company, address, site or subject."""
    repo = History(directory())
    try:
        if release is not None and Confirm.ask(
            f"Mark submission {release} unknown? Confirm the process stopped and you checked the provider",
            default=False,
        ):
            repo.release(release)
        rows = repo.rows(limit, search)
    finally:
        repo.db.close()
    table = Table(title="ZyMail  /  History", border_style="cyan")
    for col in ("ID", "UTC", "Recipient", "Company", "Subject", "Status", "Tokens"):
        table.add_column(col)
    for row in rows:
        table.add_row(
            str(row["id"]),
            row["created"][:16].replace("T", " "),
            row["recipient"],
            row["company"] or "—",
            row["subject"] or "—",
            row["status"],
            str((row["inputs"] or 0) + (row["outputs"] or 0)),
            style={"accepted": "green", "failed": "red", "unknown": "yellow"}.get(
                row["status"]
            ),
        )
    console.print(table)
    for row in rows:
        if row["error"]:
            show(f"{row['recipient']} · {row['error']}", "yellow")
