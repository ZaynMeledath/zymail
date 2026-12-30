# ZyMail

Write a job application in your terminal, review it, and send it with your CV attached.

Start with a short introduction in your own words. ZyMail looks up the company on its website and drafts an email using your introduction and the role you’re interested in. You can check the sources, change the wording, or walk away without sending anything.

```sh
zymail careers@example.com --role "Backend Engineer" --dry-run
```

That’s a preview. Replace the example address with a real one after setup. **`--dry-run` never sends an email**, though it does use your selected AI provider’s API.

[Install](#install-zymail) · [Connect Gmail](#connect-gmail) · [Set up ZyMail](#set-up-zymail) · [Send your first email](#send-your-first-email) · [Troubleshooting](#troubleshooting)

## Install ZyMail

You’ll need Python 3.10 or newer on macOS, Linux or Windows, and [pipx](https://pipx.pypa.io/stable/installation/). If you just installed pipx, run `pipx ensurepath` and open a new terminal.

From the folder containing `pyproject.toml`, run these commands.

```sh
pipx install .
zymail --version
```

You can now run `zymail` from any folder. The command is always lowercase.

Before you start, have your CV and an API key from [OpenAI](https://platform.openai.com/api-keys), [Anthropic](https://console.anthropic.com/settings/keys) or [Google AI Studio](https://aistudio.google.com/apikey) ready. Check that your account has access to web tools and any required billing enabled. Google AI credentials are separate from Gmail sign-in. If you’re using [Outlook or a custom SMTP server](#outlook-and-custom-smtp), skip the Google steps.

## Connect Gmail

You’ll do two things in Google Cloud. First, turn on the Gmail API so ZyMail can send messages. Then create an OAuth client so Google can ask you for permission in your browser. The file you’ll download, `credentials.json`, identifies that client.

**ZyMail never asks for a Gmail password or app password.** You sign in on Google’s own page.

### 1. Create a project and turn on Gmail

1. Open [Google Cloud Console](https://console.cloud.google.com/) and sign in.
2. Click the project picker at the top. Choose an existing project or click **New project**, name it **ZyMail** and click **Create**.
3. Check that the project you want is selected in the top bar. Keep that same project selected for the rest of the setup.
4. Open the [Gmail API page](https://console.cloud.google.com/apis/library/gmail.googleapis.com) and click **Enable**. If you see **Manage**, it’s already enabled.

### 2. Set up the Google sign-in screen

Open [Google Auth Platform → Branding](https://console.cloud.google.com/auth/branding). If you see **Get started**, click it. If the project already has a consent screen, you can review its settings instead.

1. For **App name**, enter **ZyMail**. This is the name you’ll see when Google asks for permission. Choose your email as the support address.
2. For **Audience**, choose **External** if you’re using a personal Gmail account. **Internal** is for people in the same Google Workspace organisation.
3. Enter a contact email, review the terms and finish creating the app.
4. Open [Audience](https://console.cloud.google.com/auth/audience). If the app is **External** and in **Testing**, find **Test users**, click **Add users**, enter the Gmail address you’ll send from and save.

That last step is easy to miss. Even if you created the project, add yourself as a test user.

### 3. Choose what ZyMail can access

Open [Data Access](https://console.cloud.google.com/auth/scopes) and click **Add or remove scopes**. Google calls each permission a *scope*. Select these three, then click **Update** and **Save**.

| Scope | What ZyMail uses it for |
| --- | --- |
| `openid` | Sign you in with Google. |
| `https://www.googleapis.com/auth/userinfo.email` | Get your verified sender address so you don’t have to type it. |
| `https://www.googleapis.com/auth/gmail.send` | Send the email and CV you’ve prepared. |

ZyMail doesn’t need to read your inbox or fetch your Google display name. You’ll choose the name recipients see during setup.

### 4. Download the credentials file

1. Open [Clients](https://console.cloud.google.com/auth/clients) and click **Create client**.
2. Choose **Desktop app** for the application type. Name it **ZyMail Desktop** and click **Create**.
3. Download the JSON file from the confirmation window. Rename it `credentials.json` if that’s easier to remember.
4. Move it somewhere private where you can keep it. You’ll paste **the path to the file** into ZyMail. Leave the file contents alone.

For example, your path might be `~/Documents/ZyMail/credentials.json` or `C:\Users\Sam\Documents\ZyMail\credentials.json`.

You’re done with Google Cloud. If the menus look different, Google’s [consent screen guide](https://developers.google.com/workspace/guides/configure-oauth-consent) and [Gmail Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python) cover the same console steps. You can skip Google’s sample code.

## Set up ZyMail

Open a terminal on the computer where you’ll sign in and run this command.

```sh
zymail setup
```

1. Select **openai**, **anthropic** or **google** and paste its API key at the hidden prompt. ZyMail retrieves models available to that key. Type part of a name and press Enter to filter, then choose a number or paste an exact ID. Use `*` to clear the filter.
2. Enter your **sender name** as you’d like it to appear in the recipient’s inbox. Choose **gmail** and paste the path to your Google JSON file.
3. Enter your **CV path**. A small PDF works well. ZyMail remembers the path, so keep the file there.
4. Choose **edit** to write a template or **import** to use a UTF-8 text file. If you’re stuck, try the [sample template](#write-a-template). Add any writing preferences and an optional signature. Type `\n` for a line break.
5. Your browser opens automatically. Choose the Google account you want to send from and allow the requested permissions. Return to the terminal and check the email address ZyMail displays.

You can check the connection at any time.

```sh
zymail auth status
```

**Already have a Gmail profile?** You can keep your CV, sender name, template and history. Run `zymail auth login --credentials "/path/to/credentials.json"` with your own path. A successful login removes the old Gmail credential from the keychain. If you previously used an app password, revoke it separately in your Google account.

## Write a template

Give ZyMail a few facts about yourself that you’d be happy to repeat in an interview. Put a note in brackets where you want the email to change for each company.

```text
Hello,

I’m a backend developer. In my last role I built a tool that helped
our support team find failed orders without asking an engineer.

[Pick one product from the company’s website and explain how my
experience could help the team working on it. Keep it to two sentences.]

Would you be open to a short conversation about the role?
```

Replace the example experience with your own. If your template already includes a sign-off, leave the setup signature blank.

```sh
zymail template show
zymail template edit
zymail template set "path/to/template.txt"
```

Importing copies the text into your profile. Editing the original file later won’t change the saved template. Templates can contain up to 32,000 characters.

The editor comes from `VISUAL`, then `EDITOR`, then vi or Windows Notepad. For VS Code, use `export EDITOR="code --wait"` in a shell or `$env:EDITOR = "code --wait"` in PowerShell. Save and close the file to return to ZyMail.

## Send your first email

Replace the example address and website with the employer’s details.

```sh
zymail careers@example.com --website https://example.com --role "Backend Engineer"
```

Check the recipient, subject, company details, sources and CV filename in the preview. Then choose what to do.

| Choice | What happens |
| --- | --- |
| **edit** | Change the subject on the first line and the body below it. Save and close the editor to review your changes. |
| **regenerate** | Research the company again and write a fresh draft. This uses more API calls. |
| **send** | Submit the email you just reviewed with the CV attached. |
| **cancel** | Leave without sending. Pressing Enter also cancels. |

Each new command creates a new draft. If you want to send the exact wording you’re looking at, choose **send** in that preview. Running the command again after a dry run creates a different draft.

### Useful options

ZyMail normally looks up the domain after the `@` in the recipient’s email. If you’re writing to a recruiter or a personal address, use `--website` to point it to the employer’s site.

| Option | When to use it |
| --- | --- |
| `--website https://example.com` | Choose the company site to research. Use a public URL without a query string, port or fragment. |
| `--role "Backend Engineer"` | Tell ZyMail which position you’re applying for. |
| `--prompt "Keep this under 150 words"` | Add instructions just for this draft. These take priority over saved preferences. |
| `--cv "path/to/CV.pdf"` | Attach a different CV for this application. |
| `--template "path/to/template.txt"` | Try a different template without replacing your default. |
| `--dry-run` | Preview only. The attempt still appears in history. |
| `--yes` | Send a new draft immediately without waiting for your approval. |

**Use `--yes` carefully.** It skips review and refuses repeat submissions. If you combine it with `--dry-run`, nothing is sent.

## Send a batch of applications

Use a UTF-8 `contacts.txt` with one address per line. Blank lines and lines starting with `#` are ignored.

```text
hr@example.com
careers@example.org
```

**Only include addresses you've verified as open to applications.** ZyMail checks for hiring inbox names such as `hr`, `careers`, `jobs` and `recruitment` and filters common personal mail providers. These checks can't establish permission. Named individuals, unrelated departments, invalid entries, duplicate addresses (ignoring case), previous submissions and opt-outs are skipped. Different hiring addresses at the same company count separately.

```sh
zymail bulk contacts.txt --dry-run
zymail bulk contacts.txt --role "Backend Engineer" --template intro.txt
zymail bulk contacts.txt --auto --retries 2
```

Each example starts a new campaign. ZyMail researches the website at each eligible address's domain, verifies sources and drafts with the configured AI model. It uses your saved template unless you supply `--template`. You can add writing instructions with `--prompt`. Your configured CV goes with each submission.

- **Review** is the default. Choose **send**, **edit**, **regenerate** or **skip** for each preview. Enter skips the current contact.
- **Preview only** with `--dry-run` uses the AI provider and never submits, even with `--auto`. Start a new campaign to generate fresh drafts for sending.
- **Automatic** with `--auto` (or `--yes`) sends without prompting. The terminal shows the current recipient, progress and outcome.

ZyMail processes contacts one at a time in file order. It starts the next contact as soon as the previous one finishes. Only one bulk run can be active at a time. ZyMail allows two extra attempts for temporary errors such as rate limits, waiting 2 then 4 seconds. Use `--retries 0` to disable campaign retries. An uncertain send is never retried automatically.

### Resume and check results

Press Ctrl+C to stop. Use the campaign ID printed at startup or find it in the log.

```sh
zymail bulk-log
zymail bulk-log 3
zymail bulk --resume 3
```

Resume uses the saved recipient list, template path, role, prompt and retry settings. Overrides apply to the current run. It reads the current template, CV and profile, and requires the original sender. Repeat `--dry-run` for a preview campaign. Review is the default on every restart, so specify `--auto` again for unattended sending.

Only unfinished drafts and queued contacts are processed. An interrupted draft is generated again. Sent, skipped, failed and uncertain rows remain in the log. For a confirmed failure, fix the cause and import the failed addresses in a new file. Check your provider's Sent folder for `sending` or `unknown` entries. A failed or uncertain result gives the campaign a nonzero exit code.

### Handle opt-outs

Every bulk email includes instructions to reply with “unsubscribe”. ZyMail doesn't read your inbox. Monitor replies and record requests promptly, including before resuming a campaign.

```sh
zymail unsubscribe hr@example.com
```

The address is blocked for both individual and bulk sends on this installation. ZyMail checks again before submission, including after review. An already submitted email can't be recalled.

## Manage your account and settings

### Change the AI provider or model

```sh
zymail provider select
zymail model select
zymail models list
zymail models refresh
zymail hr@company.com --provider anthropic --model MODEL_ID --dry-run
```

Use `provider select` to add a key or switch accounts between providers. Use `provider select --new-key` to replace a key. ZyMail stores each key separately in the system keychain and remembers each provider’s last selected model. Existing profiles retain their OpenAI selection. Your email account, template, CV and history stay in place.

Replace `MODEL_ID` with an ID from the chosen provider’s list. The `--provider` and `--model` flags apply only to that run. If you omit `--model`, ZyMail uses the saved selection for that provider.

The model menu and list reuse a local catalog for up to 24 hours. Refresh to see new releases immediately. Setup, provider changes and every new draft check the live catalog. If a model disappears or is marked deprecated, choose a replacement with `zymail model select`.

The **Web** column shows reported support for the research tool. Some providers publish limited capability information. ZyMail checks available metadata and filters common non-text tasks by name. Unknown entries may still reject generation or research. Try a dry run first. If the provider can’t verify company sources, ZyMail stops before drafting.

### Gmail sign-in

| Command | What it does |
| --- | --- |
| `zymail auth status` | Checks your connection with Google and shows the sender address. |
| `zymail auth login` | Opens the browser again. The account you choose becomes the sender. |
| `zymail auth login --credentials "path/to/credentials.json"` | Uses a replacement client file, for example if you moved it. |
| `zymail auth logout` | Asks Google to revoke access and removes local Gmail tokens. Keeps your profile, template, AI keys, client file and history. |

ZyMail refreshes access tokens automatically. If your Google project is **External** and still in **Testing**, [Google expires the refresh token after seven days](https://developers.google.com/identity/protocols/oauth2#expiration). Run `zymail auth login` when prompted. You don’t need to recreate the project.

To switch accounts, log out first, then log in with the new account. If Google was unreachable during logout, remove the app manually from [Google Account connections](https://myaccount.google.com/connections).

ZyMail remembers your client file path. You can also set `ZYMAIL_GOOGLE_CLIENT_FILE` to override it at login. Older profiles with `google-client.json` in the profile folder still work.

### Change a saved preference

```sh
zymail config list
zymail config set name "Sam Patel"
zymail config set cv "path/to/new CV.pdf"
zymail config set instructions "Use short paragraphs and UK spelling"
zymail config set signature "Best wishes, Sam"
zymail config set model MODEL_ID
```

To change your mail provider, run `zymail setup` again. Choose **keep** when asked about the template if you like the one you have.

### Outlook and custom SMTP

**Outlook** uses [Microsoft Graph](https://learn.microsoft.com/en-us/graph/api/user-sendmail). Register a public desktop app in Microsoft Entra ID, select the account types you need and add `http://localhost` as a Mobile and desktop applications redirect URI. Grant the delegated `Mail.Send` permission and obtain admin consent if required. During setup, choose **outlook**, enter your primary address and application client ID, then enter your tenant ID or `common` for a compatible multi-tenant app. Sign in through your browser. No client secret is needed. Keep the encoded message under 4 MB. A PDF under 2 MB is a good starting point.

**Custom SMTP** is for other providers that support password authentication over TLS. Choose **custom** and enter your sender address, server hostname, security mode, port and username. Use your provider’s settings, usually STARTTLS on port 587 or implicit TLS on 465. ZyMail asks for the SMTP password later in setup and checks it on the first send. For Gmail, choose **gmail**.

## Check what happened to an email

```sh
zymail history
zymail history --limit 20 --search example.com
```

Search by recipient, company, website or subject. Times are in UTC.

| Status | What to do |
| --- | --- |
| `accepted` | Your provider accepted the message. Delivery to the inbox can still fail later. |
| `unknown` | Check your Sent folder before retrying. The provider may already have the message. |
| `sending` | Wait for the current submission to finish. ZyMail blocks another send to the same address. |
| `queued` or `skipped` | Waiting in a campaign or excluded. Check `zymail bulk-log ID` for reasons. |
| `drafting` or `ready` | The application is being prepared. |
| `failed`, `cancelled` or `dry-run` | Review the error or start a new draft when you’re ready. |

If a crash left an entry stuck at `sending`, make sure the process has stopped and check your Sent folder. Then use `zymail history --release 42`, replacing `42` with the history ID. This marks the outcome as `unknown` without sending anything.

ZyMail asks for extra confirmation before you repeat an accepted or uncertain submission. It won’t automatically retry an uncertain send.

## Privacy and costs

**What goes to the AI provider?** ZyMail uses domain-restricted web search with OpenAI or Anthropic, or fetches the supplied page through Google URL Context. The drafting request includes research, website, template, role and writing instructions, with web tools disabled. OpenAI requests use `store=False`. Check your provider’s data retention settings. ZyMail attaches your CV and adds your saved signature locally. Keep personal details you don’t want to share out of templates and prompts.

**What does a draft cost?** Web tools and generation may incur API charges. ZyMail displays token counts and web calls when reported, including regenerations. Check your provider’s billing dashboard for actual charges. To show an estimate for the selected provider and model, run `zymail config set rates "INPUT,CACHED,OUTPUT,WEB"`. Replace the first three placeholders with USD prices per million tokens and the last with USD per web call. Use `zymail config set rates off` to disable estimates. Historical estimates remain in the database.

**What stays on your computer?** ZyMail keeps secrets in the system keychain. Settings, your template and local history live in `~/.config/zymail/` on macOS and Linux, or usually `%LOCALAPPDATA%\zymail` on Windows. Run `zymail config list` to see the exact folder.

The history database, `history.sqlite3`, is **unencrypted**. It can include recipients, draft text, CV filenames, errors, usage, campaign settings (including prompts) and unsubscribe records. Protect the folder and its backups. To erase history, close ZyMail and remove that database. **This also deletes opt-outs, campaign progress and duplicate protection.** Preserve and reapply opt-outs before sending again.

## Troubleshooting

| What you see | What to try |
| --- | --- |
| `zymail` command missing | Run `pipx list` and `pipx ensurepath`, then open a new terminal. |
| Google says “Access blocked” | Check the project’s **Audience → Test users** list and the account selected in the browser. A work or school account may also need administrator approval. |
| Invalid credentials file | Download a **Desktop app** JSON from **Clients**. A service account key or web client won’t work. |
| Browser sign-in times out | Use the same computer for the terminal and browser. The [desktop OAuth flow](https://developers.google.com/identity/protocols/oauth2/native-app) uses PKCE and a temporary local callback on `127.0.0.1`. Complete it within three minutes. Retry `zymail setup` if setup never finished, or `zymail auth login` for an existing profile. |
| Gmail returns 403 | Check that you enabled Gmail API in the project that issued the JSON file. Check the sending permission and quota, then run `zymail auth status`. |
| Keychain unavailable | Unlock macOS Keychain or Windows Credential Manager. On Linux, start GNOME Keyring or KWallet in your desktop session. |
| Insufficient research | Supply the employer’s homepage with `--website`. Check that the site has enough public information and that the sources match the domain. |
| AI provider error | Check billing, web tool access and rate limits. Run `zymail models refresh` and `zymail model select` to choose another model. |
| Missing or changed CV | Check that the file is readable and nonempty. Update it with `zymail config set cv "path/to/CV.pdf"` and leave it unchanged during review. |

For the full command list, run `zymail --help`. For drafting options, run `zymail send --help`.

## Update or uninstall

To update from this project folder, run `pipx install --force .`.

To remove your saved profile, credentials and template, run `zymail config reset` before uninstalling. Reset keeps your history. The Google JSON file you downloaded is yours to remove separately.

To uninstall the command, run `pipx uninstall zymail`.

## Development

Create a virtual environment with `python -m venv .venv`. Activate it with `source .venv/bin/activate` on macOS or Linux, or `.venv\Scripts\Activate.ps1` in PowerShell. Then run the following from the project folder.

```sh
python -m pip install -e ".[test]"
python -m pytest -q
```

The tests use temporary profiles and mock external services. You don’t need live accounts, and the tests won’t send email.


To add an AI provider, implement the `Provider` protocol in `src/zymail/ai.py` and register the adapter with a display label in `src/zymail/providers.py`. Return research with URLs from the provider’s tool results so the common workflow can verify them against the employer’s domain.
