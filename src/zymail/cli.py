from __future__ import annotations

import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.prompt import Confirm, Prompt

from . import ai, bulk, manage, templates
from .catalog import catalog, validate
from .config import (
    Problem,
    Settings,
    Temporary,
    address,
    cv_file,
    directory,
    load,
    website,
)
from .delivery import Uncertain, deliver
from .history import Blocked, History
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


def check_cv(cv: Path, initial_stat: os.stat_result) -> None:
    current = cv_file(cv).stat()
    if (current.st_ino, current.st_size, current.st_mtime_ns) != (
        initial_stat.st_ino,
        initial_stat.st_size,
        initial_stat.st_mtime_ns,
    ):
        raise Problem("CV changed during review. Start again with the intended file.")


def generate(
    api: ai.Provider,
    name: str,
    profile: Settings,
    usage: ai.Usage,
    site: str,
    template_text: str,
    role: str,
    prompt: str,
    *,
    campaign: bool = False,
) -> ai.Draft:
    with console.status("Researching…") as spinner, api_errors(name):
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
    parts = [draft.body, profile.signature]
    if campaign:
        parts.append(OPT_OUT)
    return ai.Draft(**{**draft.model_dump(), "body": "\n\n".join(filter(None, parts))})


OPT_OUT = 'To unsubscribe from future emails, reply with "unsubscribe".'


def review(
    recipient: str,
    site: str,
    cv: Path,
    draft: ai.Draft,
    usage: ai.Usage,
    dry_run: bool,
    yes: bool,
    *,
    campaign: bool = False,
) -> tuple[ai.Draft, str]:
    while True:
        if dry_run or not (campaign and yes):
            preview(recipient, site, cv.name, draft, usage)
        if dry_run:
            return draft, "dry-run"
        if yes:
            return draft, "send"
        cancel = "skip" if campaign else "cancel"
        choice = Prompt.ask(
            "Action",
            choices=["send", "edit", "regenerate", cancel],
            default=cancel,
            console=console,
        )
        if choice != "edit":
            return draft, choice
        draft = revise(draft)
        if campaign and not draft.body.endswith(OPT_OUT):
            draft = ai.Draft(
                **{**draft.model_dump(), "body": draft.body + "\n\n" + OPT_OUT}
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
        repo.check_contact(recipient)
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
            with console.status("Checking model…"), api_errors(name):
                validate(catalog(folder, name, token, api, refresh=True), selected)
            while True:
                draft = generate(
                    api, name, profile, usage, site, template_text, role, prompt
                )
                draft, choice = review(recipient, site, cv, draft, usage, dry_run, yes)
                if choice == "dry-run":
                    status = "dry-run"
                    show("Dry run complete. No message submitted.")
                    return
                if choice == "cancel":
                    status = "cancelled"
                    return
                if choice == "send":
                    break
        finally:
            api.close()
        if previous and not Confirm.ask(
            "Send another message to this recipient?", default=False
        ):
            status = "cancelled"
            return
        check_cv(cv, initial_stat)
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


@app.command()
def unsubscribe(recipient: str) -> None:
    """Record an opt-out for all future sends on this installation."""
    recipient = address(recipient)
    repo = History(directory())
    with closing(repo.db):
        repo.unsubscribe(recipient)
    show(f"Unsubscribed {recipient}.")


@app.command("bulk-log")
def bulk_log(campaign: Annotated[int | None, typer.Argument()] = None) -> None:
    """List campaigns or show the delivery log for a campaign ID."""
    repo = History(directory())
    with closing(repo.db):
        if campaign is None:
            for row in repo.db.execute("""SELECT campaign, min(created) AS started, count(*) AS total,
                sum(status='accepted') AS sent FROM campaign_items JOIN emails ON email=id
                GROUP BY campaign ORDER BY campaign DESC"""):
                show(
                    f"Campaign {row['campaign']} · {row['started']} · {row['sent']}/{row['total']} sent"
                )
            return
        for row in bulk.items(repo, campaign):
            show(
                f"#{row['id']} {row['recipient']} · {row['status']} {row['error'] or ''}"
            )


@dataclass(frozen=True)
class CampaignOptions:
    profile: Settings
    cv: Path
    initial_stat: os.stat_result
    template_text: str
    plan: bulk.Plan
    dry_run: bool
    auto: bool


def process_contact(
    repo: History, row: sqlite3.Row, api: ai.Provider, options: CampaignOptions
) -> str:
    profile, cv = options.profile, options.cv
    name = provider_name(profile.ai_provider)
    key, recipient, site = row["id"], row["recipient"], row["website"]
    usage = ai.Usage(
        profile.model, rates=profile.rates.get(name, {}).get(profile.model)
    )
    draft = None
    status, error = "failed", ""
    try:
        bulk.eligible(repo, recipient)
        with repo.db:
            repo.db.execute(
                "UPDATE emails SET model=?, cv=?, status='drafting' WHERE id=?",
                (profile.model, cv.name, key),
            )
        while True:
            for attempt in range(options.plan.retries + 1):
                try:
                    draft = generate(
                        api,
                        name,
                        profile,
                        usage,
                        site,
                        options.template_text,
                        options.plan.role,
                        options.plan.prompt,
                        campaign=True,
                    )
                    break
                except Temporary as exc:
                    if attempt == options.plan.retries:
                        raise
                    bulk.backoff(attempt, exc)
            draft, choice = review(
                recipient,
                site,
                cv,
                draft,
                usage,
                options.dry_run,
                options.auto,
                campaign=True,
            )
            if choice != "regenerate":
                break
        if choice == "skip":
            raise Blocked("Skipped during review.")
        if choice == "dry-run":
            status = "dry-run"
        else:
            for attempt in range(options.plan.retries + 1):
                repo.save(key, "ready", draft, usage)
                check_cv(cv, options.initial_stat)
                repo.reserve(key, recipient, None)
                try:
                    with console.status("Submitting to provider…"):
                        deliver(profile, recipient, draft, cv)
                except Temporary as exc:
                    if attempt == options.plan.retries:
                        raise
                    repo.save(key, "ready", draft, usage, str(exc))
                    bulk.backoff(attempt, exc)
                else:
                    status = "accepted"
                    break
    except Blocked as exc:
        status, error = "skipped", str(exc)
    except Uncertain as exc:
        status, error = "unknown", str(exc)
    except Problem as exc:
        error = str(exc)
    except ValidationError:
        error = "Invalid draft fields."
    # Interrupts leave drafting/ready resumable and sending blocked for manual review.
    repo.save(key, status, draft, usage, error)
    if error:
        show(error, "yellow")
    return status


@app.command("bulk")
def bulk_send(
    file: Annotated[
        Path | None,
        typer.Argument(help="UTF-8 TXT of verified company hiring addresses."),
    ] = None,
    resume: int | None = typer.Option(
        None, min=1, help="Continue a saved campaign ID instead of importing."
    ),
    auto: bool = typer.Option(
        False, "--auto", "--yes", help="Submit without individual approval."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview only. Never submit."
    ),
    retries: int | None = typer.Option(
        None, min=0, max=6, help="Extra attempts for transient failures (default 2)."
    ),
    template: Path | None = None,
    role: str | None = None,
    prompt: str | None = None,
) -> None:
    """Research and review applications. Only import employers that welcome applications."""
    if (file is None) == (resume is None):
        raise Problem("Provide either a TXT file or --resume ID.")
    folder = directory()
    profile = load(folder)
    cv = cv_file(profile.cv)
    initial_stat = cv.stat()
    name = provider_name(profile.ai_provider)
    if not profile.model:
        raise Problem("Choose a model with zymail model select.")
    repo = History(folder)
    with closing(repo.db), bulk.campaign_lock(folder):
        defaults = (
            bulk.saved_plan(repo, resume, profile.sender, dry_run)
            if resume is not None
            else bulk.Plan(template=folder / "template.txt")
        )
        overrides = dict(
            template=template.expanduser().absolute() if template else None,
            role=role,
            prompt=prompt,
            retries=retries,
        )
        plan = bulk.Plan.model_validate(
            defaults.model_dump()
            | {k: v for k, v in overrides.items() if v is not None}
        )
        template_text = templates.read(plan.template, cv)
        if file is not None:
            campaign = bulk.enqueue(
                repo, file, profile.sender, dry_run, cv, profile.model, plan
            )
        else:
            campaign = resume
        show(
            f"Campaign {campaign} · Continue with zymail bulk --resume {campaign}"
            + (" --dry-run" if dry_run else "")
        )
        rows = bulk.items(repo, campaign)
        options = CampaignOptions(
            profile, cv, initial_stat, template_text, plan, dry_run, auto
        )
        counts = Counter()
        api = None
        try:
            for index, row in enumerate(rows, 1):
                show(f"[{index}/{len(rows)}] {row['recipient']}", "bold cyan")
                status = row["status"]
                if status in ("queued", "drafting", "ready"):
                    if api is None:
                        token = secret(name, required=False)
                        api = connect(name, token)
                        with console.status("Checking model…"), api_errors(name):
                            validate(
                                catalog(folder, name, token, api, refresh=True),
                                profile.model,
                            )
                    status = process_contact(repo, row, api, options)
                elif row["error"]:
                    show(row["error"], "yellow")
                show(status, "green" if status == "accepted" else "cyan")
                counts[status] += 1
        finally:
            if api is not None:
                api.close()
        uncertain = counts["unknown"] + counts["sending"]
        show(
            f"Campaign {campaign} · {counts['accepted']} sent · {counts['failed']} failed · {counts['skipped']} skipped · {uncertain} uncertain · {counts['dry-run']} previews"
        )
        if counts["failed"] or uncertain:
            raise typer.Exit(1)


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
