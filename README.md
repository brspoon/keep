![Keep — Keep what you love. Give Plex and Jellyfin viewers a say in what stays.](docs/branding/repository-banner.png)

# Keep

[![Stable release](https://img.shields.io/docker/v/brspoon/keep/stable?label=Stable&labelColor=343b48&color=186844)](https://github.com/brspoon/keep/releases/latest)
[![Preview release](https://img.shields.io/docker/v/brspoon/keep/preview?label=Preview&labelColor=343b48&color=f2b64d)](https://github.com/brspoon/keep/releases)

[Website](https://brspoon.github.io/keep/)

Keep gives Plex and Jellyfin viewers a say in what stays. Connect [Maintainerr](https://docs.maintainerr.info/installation/) and **one media server**. Each installation uses either Plex or Jellyfin.

> **Jellyfin support is in the [3.0 beta](#install).** For production Plex servers, use the [stable release](https://github.com/brspoon/keep/releases/latest).

Keep is a self-hosted app for reviewing movies and shows before Maintainerr removes them. Viewers sign in, see what’s leaving, and choose **Keep** to give a title more time. The owner chooses how long protection lasts and can allow indefinite Keeps. Maintainerr continues to handle cleanup.

When it's time to make room, **Manage Library** lets people with the owner's permission delete movies, shows, or selected seasons they no longer want. Access can be limited to specific libraries and a person's own Seerr requests. Active Keeps are checked before deletion, and every deletion requires confirmation.

Each library shows the number and total size of the titles in view. Sort by size or use **Filters** to narrow the list by size, status, resolution, date added, your Seerr requests, your own watch status, or server-wide watch history.

In **Admin → General**, the owner can let temporary Keeps end early when the person who kept a title watches it and it no longer qualifies for Leaving. This is off by default.

Sort each library by title or choose **Leaving soonest** or **Leaving latest**. Titles already in Leaving come first, followed by titles that may qualify under the current rules, temporary Keeps, indefinite Keeps, and titles without an estimate. Dates reverse within each group. A Keep expiration ends protection and does not guarantee removal.

Keep reads each collection’s Maintainerr rules automatically. Keep shows [Leaving estimates](docs/FEATURES.md#leaving-estimates) when it can verify the relevant dates and rule conditions. Jellyfin rules use Jellyfin’s own playback data. On Plex, connect Tautulli only for rules that use its history.

- **See what's leaving.** Browse selected Maintainerr collections and the time remaining before possible removal.
- **Keep your watch plans.** Open title details to start or manage a Keep when available. See who kept each title and when protection expires.
- **Make space together.** Give trusted users controlled access to library cleanup through Radarr and Sonarr.
- **Follow Keep activity.** Owners can choose alerts for temporary Keeps, removals, extensions and indefinite Keeps in selected collections under Admin → Notifications. Pushover includes usernames. Other destinations hide them by default. All four start off. Select **Include my own Keep actions** to receive your own alerts too.
- **Keep track of temporary Keeps.** In Preferences, choose email alerts three days before your Keeps expire, when protection ends automatically, or both. Owners can also enable these alerts for selected collections in Admin → Notifications.
- **Stay informed.** Send notifications by email, Pushover, Discord, ntfy, Telegram, Gotify or outgoing webhooks.

## Sign-in and access

**Jellyfin** — Sign in with Quick Connect or your Jellyfin username and password. The administrator who completes setup becomes the Keep owner. Keep checks each user’s Jellyfin library access. The owner can narrow it further in Keep. Email is optional. When the owner enables email, users can verify an address in **Preferences** and choose which updates to receive.

**Plex** — Sign in with Plex using the account that owns the selected server or an account with access to that server. Having a Plex account alone does not grant access to Keep. Keep verifies server access for non-owner Plex accounts and rechecks it in the background. The owner can also disable an account in Keep.

Under **Admin → Users**, choose **Sync Plex users** or **Sync Jellyfin users** to refresh the people with access to your server. With Radarr or Sonarr, the owner can enable Manage Library by default for new users on either server. Automatic email enrollment is available for new Plex users when email delivery is enabled. Jellyfin users opt in themselves.

**Local accounts** — On either server, the owner can create a Keep login with an email address and password and choose at least one library in **Admin → Users**. Local users can access Keep without a media server account. A local login does not grant playback rights. There is no public registration.

After upgrading, follow the dots from the account menu to Admin to check any accounts or library mappings that need review.

See the [features and access guide](docs/FEATURES.md) for account types, permissions, integrations, and how Keep protection and library cleanup work.

## Preview

**Leaving** — see what's leaving your library and how much time remains to keep it.

![Movies leaving Jellyfin with removal countdowns and Keep buttons in dark mode.](docs/screenshots/leaving.png)

[Viewer gallery](docs/PREVIEW.md) · [Plex setup](docs/SETUP_PREVIEW.md#plex) · [Jellyfin setup](docs/SETUP_PREVIEW.md#jellyfin) · [Admin gallery](docs/ADMIN_PREVIEW.md)

See how to sign in, choose collections, manage Keeps, and set up notifications. The galleries use sample accounts and libraries.

## Before you install

Install these prerequisites on the computer where Keep will run:

- **Docker with Compose v2:** [Docker Desktop for macOS](https://docs.docker.com/desktop/setup/install/mac-install/) or [Windows](https://docs.docker.com/desktop/setup/install/windows-install/), or [Docker Engine](https://docs.docker.com/engine/install/) with the [Compose plugin](https://docs.docker.com/compose/install/linux/) on Linux. Start Docker before installing Keep; Windows must use Linux containers.
- **Python 3.9 or newer:** follow the official instructions for [Linux](https://docs.python.org/3/using/unix.html), [macOS](https://www.python.org/downloads/macos/), or [Windows](https://www.python.org/downloads/windows/). Python runs the installer; Keep itself runs inside Docker.
- **Linux / macOS:** [curl](https://curl.se/download.html) to download the installer. macOS already includes it; see [missing prerequisite help](docs/INSTALLATION.md#missing-prerequisites) if your shell cannot find it.
- **Windows:** [PowerShell 5.1 or newer](https://learn.microsoft.com/en-us/powershell/scripting/install/install-powershell-on-windows). Windows PowerShell 5.1 is sufficient; PowerShell 7 also works.
- **Your media services:** Run [Maintainerr](https://docs.maintainerr.info/installation/) with either [Plex Media Server](https://www.plex.tv/media-server-downloads/) or [Jellyfin](https://jellyfin.org/downloads/server/). Keep needs to reach both services. See [setup screenshots for both servers](docs/SETUP_PREVIEW.md).

Your account must be able to run Docker, and the computer needs internet access to download Keep. The installer checks prerequisites and stops with repair guidance if something is missing; it does not install those tools for you.

Keep starts on your local network. You do not need Git, a domain, or a reverse proxy to install it. Use HTTPS if you later make Keep accessible outside your trusted network.

## Install

> **These commands install [Keep 3.0.0-beta.1](https://github.com/brspoon/keep/releases/tag/3.0.0-beta.1).**
> Test the beta in a separate Keep installation. To run Plex and Jellyfin side by side, give each server its own Keep and Maintainerr instances.
> For production, use the [stable installer](https://github.com/brspoon/keep/blob/main/README.md#install).

After installing the prerequisites, run one command for your system on the computer where Keep will live. Then finish setup in your browser.

**Linux / macOS**

```sh
curl -fsSL https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.sh | sh
```

**Windows — PowerShell**

```powershell
irm https://raw.githubusercontent.com/brspoon/keep/3.0.0-beta.1/install.ps1 | iex
```

The installer downloads the release files into a `keep` folder in your home directory, creates private configuration and secrets, pulls the prebuilt image, and starts the web app and background worker. Once both services are healthy, it prints the local address, setup link and a temporary owner setup code. New installations use port 5000 when available and automatically select a free alternative if it is in use.

1. Open the printed `/setup` address on your phone or computer on the same network. Choose your media server and enter the setup code. Choose **Local network** or test your [public HTTPS address](docs/INSTALLATION.md#optional-https). You can change it later in **Admin → General → Keep address**.
2. For Plex, sign in as the server owner and select your server. For Jellyfin, enter the server address and sign in as an administrator using Quick Connect or a password.
3. On **Connect Maintainerr**, enter the address of the instance connected to that server. Select **Find collections** and choose at least one collection.
4. Select **Verify and finish setup**, then **Open Keep**.

Radarr, Sonarr, Seerr, Tautulli and all notification services are optional. See the [installation guide](docs/INSTALLATION.md) to choose a port or address, use an HTTPS proxy, or troubleshoot setup. Keep the installation's `.env` file and data volume private, and back them up before upgrading.

**Admin → About** checks for releases and links to the
[manual Docker upgrade guide](docs/MIGRATION.md#upgrade-an-installation).
App updates and restarts are performed on the Docker host. If you previously
enrolled a maintenance helper, read the [retirement guide](docs/MAINTENANCE.md)
before upgrading.

## Support Keep

If Keep has saved something on your watchlist, you can support its development on GitHub.

[![Buy me a coffee](docs/branding/coffee.svg)](https://github.com/sponsors/brspoon?frequency=one-time)

## Guides

- [Features and access](docs/FEATURES.md) — understand sign-in, permissions, Keep protection, library cleanup, and integrations.
- [Preview gallery](docs/PREVIEW.md) — explore Keep's main views and actions in light and dark mode.
- [Documentation index](docs/README.md) — find installation, backup, migration, API, and contributor guides.
- [Installation and configuration](docs/INSTALLATION.md)
- [Backup and restore](docs/PORTABLE_BACKUP.md)
- [Upgrade and migration](docs/MIGRATION.md)
- [API guide](docs/API.md) and [OpenAPI specification](static/openapi.json)
- [Contributing](CONTRIBUTING.md) and [development and testing](docs/DEVELOPMENT_TESTING.md)
- [Code of Conduct](CODE_OF_CONDUCT.md) and [accessibility](ACCESSIBILITY.md)
- [Security policy](SECURITY.md) and [supported versions](SUPPORT.md)
- [License](LICENSE) and [third-party notices](THIRD_PARTY.md)

Keep's own source code is licensed under MIT. Dependencies and bundled assets may have separate licenses and notices. Keep is independent of Plex, Jellyfin, Maintainerr, Radarr, Sonarr, Seerr, and Tautulli; their names identify compatible services and do not imply endorsement.

Plex and the Plex logo are trademarks of Plex and used under a license.
