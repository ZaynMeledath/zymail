from __future__ import annotations

import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

import typer
from pydantic import ValidationError
from rich.prompt import Confirm, Prompt

from . import ai, manage, templates
from .catalog import catalog, validate
from .config import Problem, address, cv_file, directory, load, website
from .delivery import Uncertain, deliver
from .history import History
from .providers import api_errors, connect, provider_name, saved
from .secrets import secret
from .ui import console, preview, show

app = typer.Typer(
    name="zymail",
    help="ZyMail helps you draft and send job applications. Run zymail EMAIL to start or zymail send --help for options.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
app.add_typer(manage.auth, name="auth")
app.add_typer(manage.config, name="config")
app.add_typer(manage.template, name="template")
app.add_typer(manage.provider_app, name="provider")
app.add_typer(manage.model_app, name="model")
app.add_typer(manage.models_app, name="models")
app.command()(manage.setup)
app.command()(manage.history)


@app.callback()
def root(
    version_flag: bool = typer.Option(
        False,
        "--version",
        is_eager=True,
        help="Show version and exit.",
        callback=lambda v: print_version(v),
    ),
) -> None:
    pass


def print_version(value: bool) -> None:
    if value:
        show("ZyMail " + version("zymail"))
        raise typer.Exit()


def revise(draft: ai.Draft) -> ai.Draft:
    text = templates.edit(draft.subject + "\n\n" + draft.body)
    subject, _, body = text.partition("\n")
    return ai.Draft(
        subject=subject, body=body, company=draft.company, sources=draft.sources
    )


@app.command()
def send(
    recipient: str,
    provider: str | None = typer.Option(
        None, "--provider", help="AI provider for this run."
    ),
    model: str | None = typer.Option(None, "--model", help="Model ID for this run."),
    cv: Path | None = typer.Option(None, help="Attach this CV instead."),
    site: str | None = typer.Option(None, "--website", help="Official company URL."),
    role: str = typer.Option("", help="Target position."),
    prompt: str = typer.Option("", help="Extra writing instructions."),
    template: Path | None = typer.Option(None, help="UTF-8 template file."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview only. Never submit."
    ),
    yes: bool = typer.Option(
        False, "--yes", help="Submit without confirmation. Refuses duplicates."
    ),
) -> None:
    """Research, preview and send an application to RECIPIENT."""
    recipient = address(recipient)
    site = website(site if site is not None else "https://" + recipient.split("@")[1])
    folder = directory()
    profile = load(folder)
    cv = cv_file(cv or profile.cv)
    initial_stat = cv.stat()
    template_text = templates.read(template or folder / "template.txt", cv, profile.cv)
    name = provider_name(provider if provider is not None else profile.ai_provider)
    selected = model if model is not None else saved(profile, name)
    if not selected:
        raise Problem(
            "No saved model for this provider. Use --model or zymail provider select."
        )
    repo = History(folder)
    usage = ai.Usage(selected, rates=profile.rates.get(name, {}).get(selected))
    draft = None
    status = "failed"
    error = ""
    key = None
    try:
        previous = None if dry_run else repo.previous(recipient)
        if previous:
            show(
                "Previously contacted or unconfirmed recipient. Review history before resending.",
                "yellow",
            )
            if yes:
                raise Problem(
                    "Duplicate blocked. Run interactively to authorise a repeat."
                )
        key = repo.start(recipient, site, cv, selected)
        token = secret(name, required=False)
        api = connect(name, token)
        try:
            while True:
                with (
                    console.status("Checking model…", spinner="dots") as spinner,
                    api_errors(name),
                ):
                    validate(catalog(folder, name, token, api, refresh=True), selected)
                    draft = ai.generate(
                        api,
                        usage,
                        site,
                        template_text,
                        profile.instructions,
                        role,
                        prompt,
                        spinner.update,
                    )
                if profile.signature:
                    draft = ai.Draft(
                        **{
                            **draft.model_dump(),
                            "body": draft.body + "\n\n" + profile.signature,
                        }
                    )
                while True:
                    preview(recipient, site, cv.name, draft, usage)
                    if dry_run:
                        status = "dry-run"
                        show("Dry run complete. No message submitted.")
                        return
                    choice = (
                        "send"
                        if yes
                        else Prompt.ask(
                            "Action",
                            choices=["send", "edit", "regenerate", "cancel"],
                            default="cancel",
                            console=console,
                        )
                    )
                    if choice == "cancel":
                        status = "cancelled"
                        return
                    if choice == "edit":
                        draft = revise(draft)
                        continue
                    break
                if choice == "send":
                    break
        finally:
            api.close()
        if previous and not Confirm.ask(
            "Send another message to this recipient?", default=False
        ):
            status = "cancelled"
            return
        current = cv_file(cv).stat()
        if (current.st_ino, current.st_size, current.st_mtime_ns) != (
            initial_stat.st_ino,
            initial_stat.st_size,
            initial_stat.st_mtime_ns,
        ):
            raise Problem(
                "CV changed during review. Start again with the intended file."
            )
        repo.save(key, "ready", draft, usage)
        repo.reserve(key, recipient, previous)
        status = "unknown"
        with console.status("Submitting to provider…"):
            try:
                deliver(profile, recipient, draft, cv)
            except Uncertain:
                raise
            except Problem:
                status = "failed"
                raise
            status = "accepted"
        show("Message accepted by the mail provider.", "bold green")
    except Problem as exc:
        error = str(exc)
        raise
    except (KeyboardInterrupt, EOFError, typer.Abort):
        if status == "failed":
            status = "cancelled"
        error = "Interrupted"
        raise
    except Exception:
        error = "Local processing error"
        raise
    finally:
        try:
            if key is not None:
                repo.save(key, status, draft, usage, error)
        except sqlite3.Error:
            raise Problem(
                f"History update failed (last state {status}). Verify before retrying."
            ) from None
        finally:
            repo.db.close()


def main() -> None:
    args = sys.argv[1:]
    if args and not args[0].startswith("-") and "@" in args[0]:
        args.insert(0, "send")
    try:
        app(args=args, prog_name="zymail")
    except Problem as exc:
        show(str(exc), "bold red")
    except ValidationError as exc:
        fields = ", ".join(
            ".".join(map(str, e["loc"])) for e in exc.errors(include_input=False)
        )
        show(f"Invalid profile or draft fields ({fields}). Check inputs.", "red")
    except sqlite3.Error:
        show("History unavailable. Check database permissions and disk space.", "red")
    except (OSError, UnicodeError):
        show(
            "File or terminal error. Check paths, UTF-8 encoding, editor and permissions.",
            "red",
        )
    except Exception:  # noqa: BLE001 - provider exceptions can contain credentials
        show("Operation failed. Check configuration and installed dependencies.", "red")
    else:
        return
    raise SystemExit(1)
