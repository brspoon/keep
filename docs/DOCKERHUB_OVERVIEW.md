![Keep — Keep what you love. Give Plex and Jellyfin viewers a say in what stays.](https://raw.githubusercontent.com/brspoon/keep/refs/heads/main/docs/branding/repository-banner.png)

[Website and screenshots](https://brspoon.github.io/keep/) · [☕ Buy me a coffee](https://github.com/sponsors/brspoon?frequency=one-time)

# Keep

Keep gives the people who use your Plex or Jellyfin server a say in what stays and what goes.

Disk space is limited, and automated cleanup helps keep a media library manageable. But a movie or show someone still plans to watch can be removed before they get around to it. Keep was created to make that decision more personal: a simple, interactive way to see what's leaving and give a title more time.

Keep runs alongside Maintainerr and one media server, either Plex or Jellyfin. Viewers sign in, browse titles scheduled for removal, and choose what they want to keep. A temporary Keep buys time to watch; the owner chooses its duration and can also allow indefinite protection. Maintainerr continues to handle the cleanup rules, while Keep gives viewers an easy way to protect the titles that matter to them.

When it's time to make room, **Manage Library** lets people with the owner's permission delete movies, shows, or selected seasons they no longer want. Access can be limited to specific libraries and a person's own Seerr requests. Active Keeps are checked before deletion, and every deletion requires confirmation.

- **See what's leaving.** Browse selected Maintainerr collections and the time remaining before possible removal.
- **Keep your watch plans.** Protect titles temporarily, manage your Keeps, and see who kept each title.
- **Make space together.** Give trusted users controlled access to library cleanup through Radarr and Sonarr.
- **Stay informed.** Optional email summaries and watch history help people decide what to keep.

<br>

## Sign-in and access

**Jellyfin** — Sign in with Quick Connect or a username and password. The administrator who finishes setup owns Keep. Users see titles in their permitted libraries and can verify an email address in Preferences to receive notifications.

**Plex** — Sign in with Plex using the account that owns the selected server or an account with access to that server. Having a Plex account alone does not grant access to Keep. Keep verifies server access for non-owner Plex accounts and rechecks it in the background. The owner can also disable an account in Keep.

**Local accounts** — On either server, the owner can invite people to use Keep with an email address and password. A local account grants access only to the libraries selected in Keep. It does not grant playback rights.

See the [features and access guide](https://github.com/brspoon/keep/blob/main/docs/FEATURES.md) for account types, permissions, integrations, and how Keep protection and library cleanup work.

## Preview

**Leaving** — see what's leaving your library and how much time remains to keep it.

![Keep's Leaving page in dark mode, showing movies with removal countdowns and Keep buttons.](https://raw.githubusercontent.com/brspoon/keep/main/docs/screenshots/leaving.png)

[Browse the preview gallery](https://github.com/brspoon/keep/blob/main/docs/PREVIEW.md) for sign-in, protected titles and library cleanup. See [setup for both servers](https://github.com/brspoon/keep/blob/main/docs/SETUP_PREVIEW.md) and the [Admin gallery](https://github.com/brspoon/keep/blob/main/docs/ADMIN_PREVIEW.md).

## Before you install

Run [Maintainerr](https://docs.maintainerr.info/installation/) with either [Plex Media Server](https://www.plex.tv/media-server-downloads/) or [Jellyfin](https://jellyfin.org/downloads/server/). Install them separately and make sure Keep can reach both. Choose a version that supports your server. The 2.x images support Plex only.

Install **Docker with Compose v2** using [Docker Desktop for macOS](https://docs.docker.com/desktop/setup/install/mac-install/) or [Windows](https://docs.docker.com/desktop/setup/install/windows-install/), or [Docker Engine](https://docs.docker.com/engine/install/) with the [Compose plugin](https://docs.docker.com/compose/install/linux/) on Linux. You also need **Python 3.9 or newer** ([Linux](https://docs.python.org/3/using/unix.html), [macOS](https://www.python.org/downloads/macos/), [Windows](https://www.python.org/downloads/windows/)) and either [curl](https://curl.se/download.html) on Linux/macOS or [PowerShell 5.1 or newer](https://learn.microsoft.com/en-us/powershell/scripting/install/install-powershell-on-windows) on Windows. macOS includes curl; Windows PowerShell 5.1 is sufficient. Start Docker, use Linux containers on Windows, and make sure your account can run Docker.

The installer checks prerequisites and stops with repair guidance if a tool is missing; it does not install those tools automatically. Python runs the installer, while Keep's application dependencies are included in this image. Radarr, Sonarr, Seerr, Tautulli, and email are optional.

## Install

After preparing the prerequisites, run the [one-command Keep installer](https://github.com/brspoon/keep#install). It creates private configuration, pulls this image, and starts two required services with Docker Compose: `keep-app` runs the web app, and `keep-digest` runs the background worker. Installers are available for Linux/macOS shells and Windows PowerShell. This image supports Linux `amd64` and `arm64`.

Open the printed `/setup` address, choose your media server and enter the setup code. Sign in as the Plex server owner or a Jellyfin administrator. Connect the Maintainerr instance that uses that server, choose at least one collection and select **Verify and finish setup**. Switching between Plex and Jellyfin requires a new Keep installation.

Follow the [installation and configuration guide](https://github.com/brspoon/keep/blob/main/docs/INSTALLATION.md) for setup, manual Compose installation, supported image tags, and HTTPS configuration. Back up your configuration and data before upgrading.

Use an explicit version tag, such as `brspoon/keep:2.40.4`, for a predictable deployment; `stable` tracks the current stable release and can change. [GitHub Releases](https://github.com/brspoon/keep/releases) provides release notes, matching source archives, and checksums. Only the latest stable release receives support and security fixes.

**Jellyfin beta** · [Keep 3.0.0-beta.1](https://github.com/brspoon/keep/releases/tag/3.0.0-beta.1) supports Plex or Jellyfin. Pin `brspoon/keep:3.0.0-beta.1` for this beta or use `brspoon/keep:preview` to follow published previews. Use a [separate installation](https://github.com/brspoon/keep/blob/3.0.0-beta.1/docs/INSTALLATION.md) for testing. If you already run Plex, connect Jellyfin to a separate Maintainerr instance.

## Integrations and API

Maintainerr supplies Leaving collections and Keep protection. Keep can estimate Leaving dates using your server’s own data. On Plex, connect Tautulli for rules that use its history. Radarr and Sonarr provide optional library cleanup, and Seerr verifies request ownership for restricted deletion. The [API guide](https://github.com/brspoon/keep/blob/main/docs/API.md) describes scoped access to Leaving and Kept lists and Keep protection. The owner manages API keys; those keys do not grant administration or media-file deletion.

## Documentation and support

- [Source code and documentation](https://github.com/brspoon/keep)
- [Releases and changelog](https://github.com/brspoon/keep/releases)
- [Backup and restore](https://github.com/brspoon/keep/blob/main/docs/PORTABLE_BACKUP.md)
- [Report a bug or request a feature](https://github.com/brspoon/keep/issues)
- [Support](https://github.com/brspoon/keep/blob/main/SUPPORT.md)
- [Contributing](https://github.com/brspoon/keep/blob/main/CONTRIBUTING.md)
- [Code of Conduct](https://github.com/brspoon/keep/blob/main/CODE_OF_CONDUCT.md)
- [Accessibility](https://github.com/brspoon/keep/blob/main/ACCESSIBILITY.md)
- [Security policy](https://github.com/brspoon/keep/security/policy)

<br>

Report suspected vulnerabilities through [GitHub's private reporting form](https://github.com/brspoon/keep/security/advisories/new). If the form is unavailable, open an issue asking the maintainer to enable private reporting without including vulnerability details, and wait for a private channel before sharing the report.

Keep's own source code is licensed under [MIT](https://github.com/brspoon/keep/blob/main/LICENSE). Dependencies and bundled assets may have separate [licenses and notices](https://github.com/brspoon/keep/blob/main/THIRD_PARTY.md). Keep is independent of Plex, Jellyfin, Maintainerr, Radarr, Sonarr, Seerr, and Tautulli; their names identify compatible services and do not imply endorsement.

Plex and the Plex logo are trademarks of Plex and used under a license.
