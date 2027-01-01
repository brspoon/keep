# Installation and configuration

> **Development preview.** These commands target 3.0.0-beta.1. Check
> [GitHub Releases](https://github.com/brspoon/keep/releases) for the prerelease before running them.
> For testing, use a separate installation with Maintainerr and either Plex
> or Jellyfin. Both support Leaving, Kept and title protection. Choose the
> server during setup. Switching between Plex and Jellyfin requires a new
> installation. For production, use the [current stable release](https://github.com/brspoon/keep/releases/latest).

## Requirements

Install the prerequisites first. Keep's one-command setup installs Keep, then
you complete ownership and service configuration in your browser.

| Prerequisite | Official installation instructions |
| --- | --- |
| Docker with Compose v2 | [Docker Desktop for macOS](https://docs.docker.com/desktop/setup/install/mac-install/) or [Windows](https://docs.docker.com/desktop/setup/install/windows-install/); on Linux, [Docker Engine](https://docs.docker.com/engine/install/) and the [Compose plugin](https://docs.docker.com/compose/install/linux/). |
| Python 3.9 or newer | [Linux](https://docs.python.org/3/using/unix.html), [macOS](https://www.python.org/downloads/macos/), or [Windows](https://www.python.org/downloads/windows/). |
| curl on Linux/macOS | [curl downloads](https://curl.se/download.html). macOS already includes curl. |
| PowerShell 5.1 or newer on Windows | Windows PowerShell 5.1 is sufficient, or [install PowerShell 7](https://learn.microsoft.com/en-us/powershell/scripting/install/install-powershell-on-windows). |
| Media server and Maintainerr | Connect [Maintainerr](https://docs.maintainerr.info/installation/) to [Plex Media Server](https://www.plex.tv/media-server-downloads/) or [Jellyfin](https://jellyfin.org/downloads/server/) before starting Keep. |

In Maintainerr, open [Services → Media Server](https://docs.maintainerr.info/configuration/#media-server)
to choose Plex or Jellyfin. Each Maintainerr instance connects to one media
server. To use both at the same time, give each server its own Maintainerr
and Keep installations.

Start Docker before running the installer. Windows requires Docker Desktop
running Linux containers; run the installer directly in PowerShell, without a
WSL terminal. Python must be available as `py -3` or `python` on Windows, or
`python3` on Linux/macOS. Python is used by the installer; the application and
worker run inside Docker with their dependencies included.

Your account must be able to run Docker, and the computer needs internet access
to download Keep. Your media server and Maintainerr must be reachable
from both Keep containers. They are not included. Docker Desktop provides the
Docker and Compose tools on Windows and macOS; on Linux you can use Docker Engine
with the Compose v2 plugin.

The installer checks prerequisites and stops with repair guidance when a tool
is missing or unusable. It does not install prerequisites or change Docker's
permissions automatically. See [missing prerequisite help](#missing-prerequisites).

Keep starts on your trusted local network. Git, a domain, and a reverse proxy
are not required. The installation uses the prebuilt `brspoon/keep:3.0.0-beta.1` image
for both the web app and worker, with a shared `keep-data` volume. Docker selects
the amd64 or arm64 image for your server.

## First installation

Once the prerequisites are ready, run one command on the computer where Keep
will live. The address, port, directory, and HTTPS examples later in this guide
are optional alternatives; they are not additional steps for a default install.

**Linux / macOS**

```sh
curl -fsSL https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.sh | sh
```

**Windows — PowerShell**

```powershell
irm https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.ps1 | iex
```

The installer checks prerequisites, downloads the release files into your home
directory's `keep` folder (`~/keep` on Linux/macOS, `$HOME\keep` on Windows),
generates signing and webhook secrets, and saves a private `.env` file. It
detects the server's private IPv4 address and tries port 5000. On a new install,
if another service is using 5000, Keep picks the first free port from 15000
through 15099 and saves it. An explicit `--port` and a saved port always stay
fixed. If none is available, choose a free port with `--port`. Keep validates the
Compose configuration, pulls the image, starts both services, and waits for
both to become healthy. It then prints the local address, a setup link such as
`http://192.168.1.100:5000/setup` and a temporary owner setup code.

### Finish setup in your browser

Follow the screenshots for [Plex](SETUP_PREVIEW.md#plex) or [Jellyfin](SETUP_PREVIEW.md#jellyfin). After setup, see the [Admin gallery](ADMIN_PREVIEW.md) for users, connections and notifications.

1. Open the printed `/setup` address on a computer or phone on the same network. Choose one media server and enter the setup code printed by the installer.
   On **Keep address**, choose **Local network** to get started. If your HTTPS domain already routes to Keep, choose **Public address** and select **Test connection**. You can add a [public address](#optional-https) later.
2. Verify the account that will own Keep.
   - **Plex** — Sign in as the server owner. Choose the server that Maintainerr uses and select **Verify and continue**. Remote Access can stay off. Keep tries HTTPS first. If Plex offers a local HTTP address instead, confirm the address and select **Connect using local HTTP** only on a trusted network. HTTP sends the Plex token without encryption. If discovery finds no usable address, retry or choose **Enter Plex settings manually**.
   - **Jellyfin** — Enter the server address, including any base path. Approve the Quick Connect code from a signed-in Jellyfin administrator account or choose **Password**. Keep saves a Jellyfin device access token in its database. It never saves your Jellyfin password.
3. Review the movie and TV libraries under your server name. Use **Change server** if you chose the wrong one. Under **Connect Maintainerr**, enter the address Keep can reach and select **Find collections**. Keep checks that Maintainerr reports the same server type and server ID.
4. Choose at least one collection. Jellyfin setup lists movie and show collections in libraries the administrator can access. If none appear, check the libraries and collections in Maintainerr. Setup only reads from Maintainerr.
5. Select **Verify and finish setup**. Keep rechecks the server and your selection. If email is enabled, Keep tests the SMTP connection and configured authentication without sending an email.
6. On **Setup verified**, select **Open Keep**. Keep opens on **Leaving**. Choose **Admin → Users** from the account menu to review access.

Radarr, Sonarr, Seerr, Tautulli and all notification services are optional.
See the [Maintainerr webhook](#maintainerr-webhook-for-notifications) for Leaving notifications.

The installer code expires after ten minutes. Rerun the installer for a fresh
code if it expires before ownership is saved. Jellyfin saves the owner and
selected collections together when verification succeeds. Use **Change server**
to cancel a pending Jellyfin pairing and disconnect its temporary session.

Plex saves ownership at sign-in. Open `/setup` to resume an unfinished setup.
If you've already saved the Plex server, Maintainerr address and collections,
review the saved settings and select **Verify services and finish setup**.
Optional connections can be configured later in **Admin → Connections**.
Existing Plex installations keep their provider and settings.

### Jellyfin accounts in the preview

The administrator who finishes setup is the only Keep owner. Other Jellyfin
administrators have ordinary member access. Keep discovers users from that server
every ten minutes, including people who haven't signed in yet. Select **Sync
Jellyfin users** in **Admin → Users** to check again. Changes here affect Keep
only. Keep matches accounts by server and user ID, so renaming a user preserves
their settings.

New users automatically follow the movie and TV libraries shared with both
them and the owner. Under **Users**, you can limit an individual's libraries,
allow indefinite Keeps or disable sign-in. Keep pauses access if it cannot
verify the directory. Accounts with time, rating or tag restrictions are held
for now.

Jellyfin sign-in works without an email address. Keep never treats a Jellyfin
username as an email address. When the owner enables and configures email in
**Admin → Notifications**, Jellyfin users with eligible collections can add
an address in **Preferences**. Select **Send code** and enter the 8-digit code
within 10 minutes. Choose **Verify email**, turn on **Receive email notifications**,
select events and collections, then save. The notification address is separate
from the owner’s recovery method. Local Keep accounts use their existing address.

With Radarr or Sonarr configured, **Admin → General** offers a Manage Library
default for new users. Changing it preserves existing permissions. Only Plex
installations with email delivery configured and enabled offer automatic email
enrollment for new users.

Under **General → Keep duration**, automatic release after watching starts
off. It applies to temporary Keeps only. Keep checks Jellyfin playback activity
for the person who kept the title and asks Maintainerr to evaluate the rules.
If the activity, access or rule result cannot be verified, protection stays
in place until the scheduled expiration.

Use **Add local user** for someone without a Jellyfin account. Choose
libraries explicitly. Share their private setup link directly or use configured
email delivery. A local account grants access to Keep only.

Keep the installation's `.env` private: it contains deployment secrets. The data
volume also holds account and service credentials. [Back up both](PORTABLE_BACKUP.md) before
upgrading or moving the installation.

### Missing prerequisites

If a prerequisite check fails, follow the reported command or official
installation link, reopen your terminal if necessary, and rerun the Keep
command. Commands that install system packages may require administrator access.
Keep does not run them automatically.

If `curl` is missing, the Linux/macOS download command cannot fetch Keep's
launcher, so the message comes from your shell before Keep can offer help.
Install curl first using your operating system's package manager:

| System | Get curl |
| --- | --- |
| Debian / Ubuntu | Run `sudo apt-get update`, then `sudo apt-get install curl`. |
| Fedora | Run `sudo dnf install curl`. |
| macOS | Try `/usr/bin/curl --version`; curl is included with macOS. If it works, restore `/usr/bin` to your shell's `PATH`. If you already use Homebrew, its [curl formula](https://formulae.brew.sh/formula/curl) is another option. |
| Other Linux distributions | Use your distribution's package manager or [curl's platform downloads](https://curl.se/download.html). |

If Python is missing or older than 3.9, use the official Python links above or
the installer's suggested package-manager command. Then check
`python3 --version` on Linux/macOS or `py -3 --version` / `python --version` on
Windows. If Docker is missing, install it using the official platform guide;
if it is installed but unavailable, start Docker and confirm your account can
run `docker info` and `docker compose version`. Use Docker's
[Linux post-installation guide](https://docs.docker.com/engine/install/linux-postinstall/)
for permission configuration; Keep does not change Docker group membership.

### Choose an address, port, or directory

If the server has several network interfaces, specify the address your phone
and computer can reach. It must be a private IPv4 address belonging to the
server. You can also choose another available port or installation directory:

**Linux / macOS**

```sh
curl -fsSL https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.sh | sh -s -- --bind-address 192.168.1.100 --port 5001 --directory "$HOME/keep"
```

**Windows — PowerShell**

```powershell
& ([scriptblock]::Create((irm 'https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.ps1'))) --bind-address 192.168.1.100 --port 5001 --directory "$HOME\keep"
```

Replace the example address with your server's address. If automatic detection
cannot find a private address, the installer asks you to supply `--bind-address`.
It does not open firewall rules or forward router ports. LAN HTTP should be used
only on a trusted network; do not expose its port directly to the internet.

The installer preserves an existing `.env`, secrets, owner, and data. Rerunning
it does not upgrade an established installation or silently change its address,
transport mode, or image. Conflicting options fail with an explanation. For an
upgrade, follow the [upgrade guide](MIGRATION.md).

### Inspect the installer before running it

The commands above execute a versioned installation script. To review the Linux/
macOS launcher first, download the same file, read it, then run it:

```sh
curl -fsSL https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.sh -o install.sh
less install.sh
sh install.sh
```

On Windows, fetch the PowerShell launcher into a variable, inspect it, then
execute that exact text:

```powershell
$installer = irm 'https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.ps1'
$installer
& ([scriptblock]::Create($installer))
```

### Troubleshooting first setup

From the installation directory, `docker compose ps` shows the two services.
Use `docker compose logs --tail 100 keep-app keep-digest` to inspect failures;
remove sensitive information before sharing logs. If both services are healthy
but your browser cannot load Keep, check the printed address, host firewall,
and whether the browser is on the same network. The installer does not
configure networking for your media server or Maintainerr.

On Windows, start Docker Desktop and select Linux containers before installing.
If Windows Defender Firewall asks about access, permit it only on your trusted
private network. Do not add a public-network rule or router port forwarding for
LAN HTTP. Check that `py -3 --version` or `python --version` reports Python 3.9
or newer; a Microsoft Store shortcut alone is not a working Python installation.

If the download returns 404 or the image pull is denied, check the release tag
and your connection to GitHub or Docker Hub. Keep's published releases and images
are public. To test the installer from a local source checkout, use:

```sh
python3 scripts/install_keep.py --start --source-directory .
```

On Windows, replace `python3` with `py -3` or `python`.

This runs the same installer with local release files. It still needs access
to the selected container image.

## Optional HTTPS

### Add a public address

You can start on your local network and add a domain whenever you're ready.
In **Admin → General → Keep address**, select **Change address** and choose
**Public address**. Use the same steps during initial setup if you already have
a domain. Keep doesn't create DNS records, install certificates or configure
your proxy or tunnel.

In **Local network** mode, Keep shows just the address viewers can copy.
Choosing **Public address** also shows connection targets for a reverse proxy
or Cloudflare Tunnel. Choose one target based on where the proxy runs.

| Where the proxy or tunnel runs | Address to use |
| --- | --- |
| On the same Docker network as Keep | `http://keep-app:5000` with the supplied Compose file |
| On the host or elsewhere on your LAN | The host address shown by Keep, for example `http://192.168.1.100:15000` |
| On the host with a loopback-only installation | The printed loopback address, for example `http://127.0.0.1:5000` |

On a shared Docker network, the proxy can reach the **keep-app** service
directly by name. Keep listens on port 5000 inside the container even if
the host publishes another port. A proxy in a separate Compose project must
join the same network to use that name. The host address must be reachable
from wherever the proxy runs. Loopback in another container points to that
container itself.

Forward the whole site, preserve the public Host header including any custom
port, and use a valid HTTPS certificate. In Keep, enter the address people
will open, such as `https://keep.example.com`, without a path or `/setup`.
Select **Test connection**. Your browser checks that the address reaches this
installation. A proxy sign-in page, redirect or rewritten host can interrupt
the check. It only verifies access from that browser.

Select **Continue** during setup or **Review change** in General. Sign in at
the new address with your Plex or Jellyfin owner account. Keep uses the new
address for sign-in, invitations, password resets and notification links.
Update bookmarks, webhook destinations and API clients, and resend outstanding
invitations or password reset links. A failed check or canceled sign-in leaves
the current address in place.

### Install with an existing HTTPS address

Pass `--url` to skip the browser address choice. Replace the example hostname
with the hostname configured in your proxy.

**Linux / macOS**

```sh
curl -fsSL https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.sh | sh -s -- --url https://keep.example.com
```

**Windows — PowerShell**

```powershell
& ([scriptblock]::Create((irm 'https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.ps1'))) --url https://keep.example.com
```

With `--url`, Keep binds to loopback by default. All public addresses use
secure session cookies. Upgrades keep your existing address. Changing it in
General saves a setting shared by the web app and worker without editing
`.env` or recreating containers. The installer still controls the host
binding and port. A change in General does not close the published port.
Keep it on a trusted network and restrict direct access to the proxy as needed.

### Change or recover the address

To change domains, leave the old route working until you confirm the new one.
To return to a local address, open General from your trusted network, choose
**Local network**, test the address and confirm with the owner account.
A loopback-only binding needs a reachable private host binding first. Remove
the external route separately if it is no longer needed.

If you lose access after a change, run this from the installation directory
to restore the address configured in `KEEP_URL`. This leaves the owner,
connections and library data intact.

```sh
docker compose exec keep-app python -m onboarding reset-address
```

Enable HTTPS, reject arbitrary Host headers, and avoid logging
`/auth/local/setup/` paths, which contain short-lived setup credentials. Keep
does not trust client-supplied forwarding headers. Use proxy-side rate limits
and configure HSTS at the proxy.

## Upgrades and source builds

**Admin → About** checks for releases and links to the
[manual Docker upgrade guide](MIGRATION.md#upgrade-an-installation). Updates and
restarts run through Docker on the host. The installer supports Python 3.9 or
newer on Linux, macOS, and Windows; it does not install a host service or
automatically upgrade an existing installation.

If you previously enrolled a maintenance helper, follow the
[retirement guide](MAINTENANCE.md) before upgrading. Finish or recover pending
operations and preserve their state and backups.

Before upgrading, restoring, or moving an existing installation, read the
[backup and restore guide](PORTABLE_BACKUP.md) and the
[upgrade and migration guide](MIGRATION.md). Keep's database lives in the shared
`keep-data` volume. Preserve that volume and back it up with the deployment
configuration before changing image versions. Keep both services on the same
version. Use a versioned image reference for a planned upgrade or rollback;
`stable` is mutable. See the [support policy](../SUPPORT.md) for supported
releases.

To build from source, download and extract a source release or use a source
checkout; the minimal installation folder does not include the build overlay.
Create configuration for that source directory, then use `compose.build.yml`.
Source builders may need to authenticate to Docker Hardened Images with
`docker login dhi.io`:

```sh
python3 scripts/install_keep.py --url https://keep.example.com
docker compose -f compose.yml -f compose.build.yml config --quiet
docker compose -f compose.yml -f compose.build.yml up -d --build
```

This advanced example uses an existing HTTPS proxy. Keep the source build
separate from an established installation unless you are deliberately upgrading
that installation with a verified backup.

## Legacy data-volume permissions

This repair applies only to existing volumes created by an older Keep image
whose `/app/data` directory is still mode `0755`. It is not part of a new
installation. A new image cannot change directory metadata in a volume Docker
has already created. If the portable backup helper reports this permission
problem, back up your deployment and database first. Then stop both services,
repair only the data directory, verify it, and complete the backup before
starting or upgrading Keep:

```sh
docker compose stop keep-app keep-digest
docker compose ps --all
docker compose run --rm --no-deps --user 0:0 --entrypoint python keep-app -c '
import os, stat
path = "/app/data"
info = os.lstat(path)
if not stat.S_ISDIR(info.st_mode):
    raise SystemExit("/app/data must be a real directory")
os.chown(path, 10001, 10001, follow_symlinks=False)
os.chmod(path, 0o700, follow_symlinks=False)
info = os.stat(path)
assert info.st_uid == 10001 and stat.S_IMODE(info.st_mode) == 0o700
'
```

This one-off command uses the existing Compose data volume and does not change
the database or its files. Keep both services stopped until the repair and
backup are complete. Do not create a replacement empty volume during an upgrade
or recovery.

## Networks and proxies

Connections provides a protocol chooser, hostname, port and optional base path.
New connections start with their standard service port. You can also paste a
complete HTTP or HTTPS URL into the hostname field. Existing saved addresses
keep their effective protocol, port and path until you edit them. SMTP uses its
own host, port and encryption fields.

Container URLs must be reachable from the containers. `localhost` refers to the
container itself, not the host. Add a private Docker network override or a host
route suitable for your OS when your media server or Maintainerr runs elsewhere. Avoid putting
service tokens in URLs. Use HTTPS for services across an untrusted network.

By default rate limits use the direct peer address and ignore client-supplied
forwarding headers. Behind a proxy this groups clients by proxy address. Do not
change proxy trust casually: only trust headers from an isolated proxy path.
Use proxy-side per-client rate limits as well. Configure HSTS at the HTTPS proxy.

## Precedence and storage

For most settings, an explicit environment variable takes precedence over a saved
SQLite setting, followed by the generic default. Omit a variable entirely to
enable UI management; a blank environment value still wins and may fail validation.
Plex's server address, machine identifier and administrator token can always be
edited by the owner. Environment values provide their initial settings until an
explicit Save Plex or verified Connect / Reconnect replaces the supplied fields.
Older saved values do not override the environment automatically.
Supply the identical `.env` to both services. Each web
request and worker iteration reads a consistent settings snapshot, so updates
apply on the next operation without restarting. The signing secret, browser URL,
transport mode, and webhook secret remain deployment-controlled.
Owner identity is persisted in SQLite; a configured PLEX_OWNER_ID must match it.
Keep refuses a conflicting owner instead of reassigning ownership.

Data is stored in `keep-data` at `/app/data/keep.sqlite3`. Both services share the
volume. Saved credentials are masked by default and never included in page HTML or
exception logs. The owner can deliberately reveal a supported service credential, including an environment override;
Keep fetches it through an owner-only, CSRF-protected, non-cacheable request.
Hide removes the revealed value from the page; it is also concealed after 30
seconds, when the page becomes hidden, or when a form is submitted. A typed
replacement is masked but retained so it can be saved. Environment
credentials can be revealed; deployment-managed fields outside Plex remain read-only.
Credentials are stored in plaintext
in the protected volume, so backups and volume access must be treated as access
to credentials. Restrict host and Docker access.

Blank credential and masked machine-identifier submissions retain existing values.
To replace one, type the replacement and save that service. Eye controls reveal
the saved value on demand; simply revealing and saving does not replace it.
There is no Clear checkbox or Remove credential button. Deleting the text and
saving does not erase the stored credential. Optional text fields such as SMTP
username can be emptied. Use Connect/Reconnect Plex to replace a Plex connection
through authorization and verified server selection. Each card saves independently to SQLite; Keep never edits the container
configuration or environment. Plex changes take effect from SQLite on the next
operation in both services, without changing the environment or owner identity.
For other services, to move a deployed setting into UI management,
back up the database and deployment files, copy the current effective value into
SQLite, then remove its override from every configuration source for both web and
worker. Recreate both affected services and verify effective settings and health.
Removing an override alone can reactivate an older SQLite value. The UI does not
perform this deployment migration automatically.

## Docker health checks

When running Keep without Compose in a tool such as Dockhand, leave the
health check set to the image default. The web container checks `/health` on
port 5000. The worker (`python -u app.py --digest-worker`) checks for a
heartbeat less than five minutes old. Keep the containers in separate PID
namespaces (Docker’s default) so the check can identify the worker.
No shell command is needed. The supplied Compose file sets its own checks.

## Email and local accounts

Email is disabled by default. In **Admin → Notifications**, configure the SMTP host, port, security (`ssl` or
`starttls`), optional username/password, sender address and display name, then
check Enable email delivery. TLS certificate verification remains enabled.
Test SMTP checks the saved connection, TLS and optional authentication without
sending an email. It does not verify sender acceptance or inbox delivery.

With email disabled, email digests pause without consuming their queued work.
Other enabled notification services continue to work. Self-service
password reset directs users to the owner. Creating a local account or requesting
its setup/reset link as owner displays a private one-use link, valid for 24 hours,
for delivery out of band. The page is not cached and sends no referrer. Reissuing
a link invalidates the prior link. Disabling an account invalidates its links and
sessions. Turning email back on may resume queued email notifications; inspect them first.

Changing selected collections does not delete historical keeps or saved recipient
preferences. Unselected collections leave the active views; selecting them again
restores their visibility and management controls. Existing Keeps in unselected
collections continue blocking library deletion. Temporary Keeps still expire on
their saved schedule; indefinite Keeps remain until explicitly removed. If Keep
cannot verify a retained collection, deletion fails safely. Reselect the collection
to manage its Keeps; removing a collection selection does not remove protection.
Subscription choices for newly selected collections
must be reviewed by the owner and recipients.

## Pushover and notification preferences

Open **Admin → Notifications** to set up email, Pushover, Discord, ntfy,
Telegram, Gotify or outgoing webhooks. Only the owner can configure these
services. Each channel, topic, chat, application or webhook has separate
events and collections. Usernames start hidden for these destinations.
Save and enable a destination before testing it. Keep stores credentials in
its database. Protect the database and its backups. Manage email
subscriptions in **Admin → Users** and review deliveries in **Admin → Activity**.
When upgrading, Keep pauses enabled subscriptions without a unique account
match. A dot on the account menu leads the owner to Admin and the tabs that
need review. Some items appear after the first account sync or connection check.

For Pushover, register an application in your [Pushover account](https://pushover.net/apps/build)
and save its application token under **Admin → Notifications**. Pushover is
available only to the Keep owner. On the same page, save your user key,
optionally select a device, and choose events and collections. Keep uses
normal-priority notifications. See the
[Pushover API guide](https://pushover.net/api) for tokens, keys, and device names.
Saved Pushover tokens and user keys cannot be revealed in Keep; replace or clear
them through their respective settings.

Email and Pushover choices are independent. Pushover starts with new events after
activation; enabling it does not replay an earlier email backlog. Re-enabling
Pushover or changing its key, device, or application token starts a new delivery
generation. Account disablement, lost server access, or a change of owner stops
the former owner's push notifications. Existing user keys remain saved on
upgrade, but non-owner accounts cannot configure or receive Pushover notifications.

For Discord, go to **Edit Channel → Integrations → Webhooks** in Discord and
copy the webhook URL. In **Admin → Notifications → Discord**, select **Add
channel**, enter a name and paste the URL. Only the Keep owner can configure
channels. Treat the URL like a password. Keep stores it in its database and
leaves the field blank on future visits. Protect the database and backups.

Choose events and collections separately for each channel. Everyone in the
channel can see the selected notifications, including titles, available poster
art and links to Keep. **Show usernames** starts off. Leaving summaries show
up to ten titles and a count of any others. Save and enable a channel before
choosing **Send test to channel**. Replacing the webhook or re-enabling a
channel starts with new events. Removing it stops delivery from Keep and
leaves the webhook in Discord.

For **ntfy**, choose **Add topic**. Enter a display name for Activity, the server
URL (default `https://ntfy.sh`), the topic you subscribe to, and an optional
access token. Use HTTPS for tokens. Only use HTTP on a trusted private network.
Choose a priority, events and collections, then save and send a test. Keep hides
the saved topic and token. Changing servers requires entering the topic again
and replacing or removing any saved token.

Anyone who knows a public topic can read or send messages. Restrict access
in [ntfy](https://docs.ntfy.sh/config/#access-control) before sharing library
details. A token for publishing alone does not make a topic private.

For **Telegram**, create a bot with `/newbot` in [BotFather](https://t.me/BotFather).
Start a private chat with the bot, add it to a group, or grant it permission to
post in a channel. Use a public channel’s `@username` or a numeric chat ID.
Send a command to the bot or post in the channel. Use the Telegram Bot API’s
[getUpdates](https://core.telegram.org/bots/api#getupdates) method with your
bot token and look for `message.chat.id` or `channel_post.chat.id`. Include
any minus sign. If your bot already has a webhook, use the ID from its
existing updates. Keep never reads your conversations.

Choose **Add chat** and enter a display name, bot token and chat ID. Everyone
in that chat can see the selected messages, including available posters and
links to Keep. Save and test each chat separately.

For **Gotify**, open **Apps** on your Gotify server and create an application.
Choose **Add application** in Keep and enter its name, server URL and
application token. Use HTTPS to protect the token. Only use plain HTTP on a
trusted private network. Re-enter the token when changing servers. Choose
priorities from 0 to 10. Connection and job failures default to 8 and other
messages default to 5. Save and send a test.

For **Webhooks**, add a display name and the destination URL. Keep sends an
outgoing JSON POST. Use HTTPS for credentials, authentication headers and query
strings. Keep hides the URL and header values after saving. Entering new headers
replaces the saved set. When changing the URL, replace or remove any saved headers.

The standard body contains `event`, `title`, `message` and `url`. Leaving summaries
use `LEAVING_SUMMARY` and include an `items` array with the title, year, collection,
days remaining and reminder flag. Tests use `test`. To customize the body, enter a
JSON object such as `{"text":"{title} — {message}","link":"{url}"}`. You can also
use `{event}` in string values. Keep shows this template in settings, so put
secrets in authentication headers. A test shows the HTTP response status when
available. A 2xx response means the endpoint accepted the message. Keep never
follows redirects. Check uncertain sends in Activity before retrying.

**Send me a test** sends a fixed message only to the owner's saved
destination. The email test requires enabled, configured email; the Pushover test
requires a saved application token and personal user key. Tests are limited to
prevent repeated sends. Provider acceptance does not prove inbox or device delivery.

The owner can choose connection, job, and available-update alerts in Preferences
for email or in Admin → Notifications for other services. Other accounts can opt in or
out of email, choose collections and select Leaving summaries, seven-day
reminders or both.

Job failures appear in **Admin → Jobs** immediately. Failure alerts require
repeated failures from distinct job runs and a failure lasting at least five
minutes. Short interruptions that recover before an alert qualifies stay quiet.
Recovery alerts go only to recipients whose failure alert was accepted by the
notification provider.

An uncertain delivery is held for review rather than automatically resent. Check
the destination before choosing **Resend**, which can create a duplicate.
Discarding a delivery changes only its notification record.

## Deliberate service overrides

New installations configure services in the owner UI; no service variables are
needed in `.env`. Advanced deployments may explicitly override `PLEX_SERVER_URL`,
`PLEX_MACHINE_IDENTIFIER`, `PLEX_ADMIN_TOKEN`, `MAINTAINERR_URL`, `KEEP_COLLECTIONS`,
`RADARR_URL`, `RADARR_API_KEY`, `SONARR_URL`, `SONARR_API_KEY`,
`SEERR_URL`, `SEERR_API_KEY`, `TAUTULLI_URL`, `TAUTULLI_API_KEY`,
`EMAIL_ENABLED`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`,
`SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_SENDER_NAME`, `PUSHOVER_ENABLED`, or
`PUSHOVER_APP_TOKEN`. Overridden fields identify
their source and cannot be changed through the UI, except for the three Plex
connection fields described above. TLS uses `ssl` internally
(usually port 465); STARTTLS uses `starttls` (usually port 587).

## Deleting media on slow storage

If Radarr or Sonarr takes more than 20 seconds to remove files, add these
optional settings to the Compose `.env` file and run `docker compose up -d`
from the installation directory. For example, for a slow NAS use

```dotenv
KEEP_DELETE_TIMEOUT=90
KEEP_DELETE_BUDGET=180
```

- `KEEP_DELETE_TIMEOUT` sets the timeout for each Radarr or Sonarr DELETE
  request. The default is 20 seconds. Reads and other requests keep their
  existing timeouts.
- `KEEP_DELETE_BUDGET` gives the deletion workflow 60 seconds by default.
  Keep limits each media service request to the remaining time and stops
  starting new requests when that time runs out. Allow time for permission
  checks, file removal, title removal and verification.

Both values must be whole seconds from 1 to 600. Invalid values prevent
startup. The budget is not a hard wall-clock limit. A reverse proxy may
also have its own timeout. Longer waits can delay other Keep changes.

If a request times out, Radarr or Sonarr may still finish it. Check the
title and files in the media service and reload the library before retrying.

## Optional integrations and background checks

- Radarr and Sonarr provide Library Management inventory and file deletion through
  their APIs. In **Admin → Connections**, test each service to discover its root
  folders. Keep matches manager folders to media libraries by path.
  On Plex, resolve ambiguous mappings by choosing the library that contains
  the entire folder or selecting **Exclude from mapping**, then save.
  On Jellyfin, use matching paths in Jellyfin and the manager. Keep checks
  the shared library, title ID and file location. It omits uncertain matches.
  Grant management access only to trusted users. Do not mount media into
  Keep. Active Keeps block deletion.
- Seerr provides request history, stable account matching and requester-scoped
  deletion checks. Local accounts require explicit owner links. The worker imports
  history after configuration and every 15 minutes after success by default;
  history becomes stale after 24 hours. Successful deletions queue a Seerr availability-sync job.
  See [Seerr setup and deletion policy](seerr-attribution.md).
- On Plex, Tautulli supplies watch history and watched percentages for rules that use it.
  See [Leaving estimate setup](#leaving-estimate-setup) for Plex and mixed rules.
- SMTP enables invitations, resets and Leaving summaries. A successful SMTP probe
  proves connection/TLS/authentication, not sender acceptance or inbox delivery.

Keep's `keep-digest` worker also performs read-only background connection checks.
By default it checks Maintainerr every 15 minutes, the selected media server
and configured Radarr, Sonarr and Tautulli connections hourly, and enabled SMTP
daily. Tautulli is available on Plex only. Account access refreshes every
15 minutes on Plex and every 10 minutes on Jellyfin by default. The owner can
adjust connection checks, account access, Seerr history and Leaving reminder scans
under **Admin → Jobs**. Connection-probe failures retry after five minutes;
Seerr history refreshes use their separate backoff. Seerr's scheduled refresh
supplies its health state. Connections shows pending, healthy, retrying, overdue and repeated
failure states. A manual Test always uses saved settings and gives temporary toast
feedback; it does not save typed changes or prove continuous service health. If a
form has unsaved edits, Keep asks before running the test and explains that the
page response will discard those edits. Save first to test the new values.

Account, Preferences, connection and collection-selection forms protect
unsaved edits before navigation or another action. Connection diagnostics identify
common DNS, refusal, timeout, TLS, authentication, HTTP and service-response issues
without echoing service URLs, credentials or raw response text.

## Leaving estimate setup

Keep reads the rules for each selected Maintainerr collection. There’s no source
selector or migration step. Existing Tautulli users can keep their settings.

1. In **Admin → Connections**, verify that Keep and Maintainerr use the same
   media server. On Plex, use the server owner account. On Jellyfin, use the
   administrator who finished setup.
2. Select **Save Maintainerr**, then **Test Maintainerr**. Choose the collections
   you want Keep to show and select **Save collection selection**.
3. Check which conditions each collection uses. On Plex, connect Tautulli only if a
   rule uses its history. For rules based on the date added to Radarr or Sonarr,
   connect the corresponding service. Manage Library also needs Radarr for
   movies or Sonarr for shows.
4. Open **FAQ → Leaving & watching → Why is a title here?** to review the
   supported rules. Check **Title Details** for an individual estimate.

**Jellyfin** uses native dates and playback data. Supported rules include date
added, last play, play count, movie watched status, the number of episodes
played and the last episode added. Jellyfin estimates do not use Tautulli.

**Plex** watch history includes other viewers, but manual watch marks can depend
on the connected account. Keep supports relative age conditions for the Plex date added and last view,
plus the date the last episode was added. For that episode, Keep uses the
highest episode number in the highest numbered season. Adding an older episode
later doesn’t reset the date. Movie rules can check watched status or an exact
view count. Show rules can check an exact number of plays, distinct episodes
played, or episodes marked watched.

For Tautulli, Keep supports last-view dates and zero qualifying views or watched
episodes. Its watched percentages apply only to Tautulli conditions. If a rule
combines sources, Keep checks each one separately. A date-only rule needs no
watch history.

**If an estimate is missing**, check the title’s library match, the active
rules, and the saved connections those rules use. A missing Plex history total,
an unsupported comparison, or a collection percentage override that differs
from Tautulli’s setting can prevent an estimate. Keep won’t substitute Plex
history for unavailable Tautulli data. A connection test alone can’t verify
every title or rule.

<a id="maintainerr-webhook-for-email-summaries"></a>

## Maintainerr webhook for notifications

Configure this in Maintainerr, separately from Keep's service connection:

1. Open **Settings → Notifications** and create an enabled **Webhook** agent.
2. Set its URL to your Keep address followed by `/api/webhooks/maintainerr`,
   for example `http://192.168.1.100:5000/api/webhooks/maintainerr` on a trusted LAN
   or `https://keep.example.com/api/webhooks/maintainerr` through HTTPS.
   Maintainerr must reach that route; a reverse-proxy login
   or access gateway must permit the machine request with its webhook credential.
3. Set **Auth Header** to `Bearer YOUR_KEEP_WEBHOOK_SECRET`, using the exact secret
   configured in Keep's `.env`. Replace the placeholder privately; do not put the
   secret in the URL or a public screenshot.
4. Use this JSON payload template:

   ```json
   {"notificationType": "{{notification_type}}"}
   ```

   Maintainerr flattens extra event fields into the payload, including
   `collectionName` and `mediaItems`; each media item includes `mediaServerId`.
   Keep needs these fields for new-entry events. Aggregated removal warnings may
   omit a collection name; Keep resolves membership in the worker. This contract
   is documented in [Maintainerr 3.22.0 notifications](https://docs.maintainerr.info/3.22.0/notifications/).
   Verify your installed version's payload rather than substituting title names.
5. Enable **Media Added to Collection** and **Media About to be Handled**; set
   the advance warning to seven days. Attach the agent to every rule group whose
   collection you selected in Keep, and save each rule group. Collection names
   for new-entry events must match Keep's saved labels; refresh/resave the selected
   collections after renaming them in Maintainerr.
6. Configure a notification service in Keep, then verify a controlled event with a
   disposable title and an explicitly chosen test recipient. Maintainerr's generic
   Test notification is ignored by Keep and does not prove media-event queuing or
   inbox delivery. A Keep response of `queued` proves queue acceptance only.

Keep handles `MEDIA_ADDED_TO_COLLECTION` and `MEDIA_ABOUT_TO_BE_HANDLED`; other
notification types return `ignored`. Invalid authorization returns HTTP 401;
unknown new-entry collections or missing media IDs return HTTP 400. Inspect
sanitized service logs when diagnosing delivery. Reminder catch-up complements
webhooks; it does not replace the new-entry notification agent.

## Leaving reminders and email appearance

Maintainerr webhooks enqueue new Leaving events and seven-day reminders; they
never send mail in the HTTP request. Its timer can combine several collections
without a collection name. Keep resolves those title IDs against the currently
configured, active collections in the worker.

The email worker also scans those collections on startup and every 15 minutes by
default. The owner can change the Title reminders frequency under **Admin → Jobs**.
Active, unprotected titles with a known future deadline within seven days are
queued even if the original webhook was missed. Kept or removed titles are
excluded. Unknown dates or retention never create guessed reminders. The normal
10-minute quiet window consolidates events; recipients keep their chosen lists.

The same scan checks temporary Keeps in the final three days of protection.
In **Preferences → Email → Events**, viewers can choose a three-day reminder,
an email after their own Keeps expire automatically, or both.
Owners can choose alerts before and after automatic expiry
under **Admin → Notifications**. Each channel follows its own
collection selections. Extending a Keep moves the reminder to the new deadline.

A durable SQLite reminder claim identifies each collection, title, and Leaving
entry timestamp. It survives queue cleanup and restarts; repeated scans or
webhooks do not resend the same reminder. A new Leaving entry can generate a new
reminder. SMTP failures or interrupted sending still hold a batch for review,
since SMTP cannot guarantee whether a failed attempt reached the recipient.
The startup scan can catch up existing titles: releases before 2.17.3 did not
retain per-title completed reminder history, so historical duplicate detection
cannot be reconstructed for emails already sent before this upgrade.

Digest, account invitation, and password reset emails share Keep’s brand yellow,
dark text on primary buttons, and theme-aware surfaces and status labels. Inline
light styling is the fallback when an email client strips stylesheet rules.
`prefers-color-scheme: dark` adapts supporting clients to their system preference;
client-specific automatic recoloring or missing media-query support can affect
rendering. This is independent of the recipient’s saved app appearance.

## Updating a Jellyfin server address

If the server moves, use **Admin → Connections → Jellyfin**, edit the address
and choose **Save Jellyfin**. Test checks the saved address. Connect / Reconnect
starts sign-in at the saved address.

If Keep cannot reach the old address, a signed-in owner can enter the new
address on the reconnect screen. Include the protocol, port and any base path.
Choose **Continue with Jellyfin**. If the server is only temporarily down,
choose **Retry saved address** when it comes back.

To set up optional recovery delivery in advance, open **Admin → Notifications**
as the Jellyfin owner. Under **Account recovery**, choose one enabled service
that only you can access. Keep supports email through your configured SMTP
server, your Pushover devices, a private Telegram chat or a personal Gotify
application over HTTPS. For email, enter your recovery address. Choose
**Send verification code**, then enter the code and choose **Verify and save**.
Your previous method stays active until you verify the replacement.

If you are signed out, choose **Sign in with Jellyfin** and follow
**Server moved? Update address**. You can also open
`/login/jellyfin/recover` on your Keep installation. If you verified a method,
request a code and enter it in the same browser. The page shows only the
service name. If you have no verified method or delivery fails, Keep shows the
Docker command instead.

If a message never arrives, open `/login/jellyfin/recover?method=docker`.
Run this command in the Keep installation folder on the Docker host.

```sh
docker compose exec keep-app python -m onboarding recover-jellyfin
```

Enter the private code and new address in Keep. Each code expires after ten
minutes and works once. A new Docker code replaces the previous Docker code.
A new message replaces the previous code requested in that browser.

Confirm the change with the original Jellyfin owner using Quick Connect or a
password. Keep checks the server identity, administrator account and selected
Maintainerr collections before saving. If a check fails, the saved connection
stays in place. Update Maintainerr separately if its Jellyfin address also
changed. After saving, Keep uses the new owner session to sign out its
previous device by ID and verify that the current device remains. The old
address can be offline. If Keep cannot confirm sign-out, the new connection
stays saved. Review **Dashboard → Devices** in Jellyfin and remove only an
entry you can identify as the previous Keep session.

## Automatic Plex connection and recovery

Connect / Reconnect Plex is an owner-only, CSRF-protected action. Ordinary Plex
sign-in never changes service settings. Selection always requires confirmation,
including installations with one server; reconnect replaces the saved connection
only after verification. The owner can also edit every Plex connection field
manually, before or after connecting. Saving a replacement takes precedence over
an environment-provided initial value; reconnect does not change owner identity.

Automatic discovery uses only advertised HTTPS connections with certificate
verification. If none are reachable, check Plex secure-connection settings,
DNS and Keep's runtime network access. Advanced manual controls support a private
HTTP endpoint where deliberately needed; Keep never silently downgrades TLS.
Plex resource credentials may carry broad privileges; Keep makes no narrow-scope
claim. It retains only the selected resource credential. The account authorization
token is used in memory for identity/resource lookup and is not saved.

Authorization flows and unselected resource credentials expire after ten minutes;
web requests and worker iterations delete expired rows. Consumption deletes rows
immediately. SQLite secure deletion is enabled for these records, but backups,
filesystem snapshots and storage recovery can retain older data. Protect them as
credentials. Session cookies contain random flow bindings, never Plex credentials.

The bootstrap command refuses established ownership and legacy databases with
profiles but no owner. Recover those by restoring the correct original owner
configuration. Do not delete profiles or the installation record to reset setup.
After bootstrap-based installation, rolling back to a release before 2.3 requires
setting PLEX_OWNER_ID to the persisted installation owner; earlier releases cannot
read bootstrap ownership. Use a matching pre-upgrade backup when restoring, and
never replace the database with an empty volume.
