# Admin gallery

[General](#general) · [Users](#users) · [Notifications](#notifications) · [Connections](#connections) · [Activity](#activity) · [Jobs](#jobs) · [API keys](#api-keys) · [API reference](#api-reference) · [About](#about)

Open **Admin** from the owner’s account menu. These examples use sample accounts and activity. The available settings depend on the media server and connected services.

## General

Choose how long temporary Keeps last. The owner can also let a Keep end early after the person who protected a title watches it and the title no longer qualifies for Leaving.

![General settings with a 30-day Keep duration and automatic release after watching turned off.](screenshots/admin-general.png)

### Defaults for new users

On Jellyfin, configuring Radarr or Sonarr adds **Jellyfin users** to General. **Automatically enable Manage Library** limits deletion to the user’s own eligible requests in verified shared libraries. Jellyfin users opt in to email themselves under [Preferences](#what-viewers-see).

![General with a local address and the Jellyfin users panel showing the Manage Library default.](screenshots/jellyfin-defaults.png)

On Plex, the owner can also enable email automatically for new users when email delivery is configured. This example uses a public address, so Keep shows the [reverse proxy targets](INSTALLATION.md#optional-https) alongside it.

![General with a public address, proxy targets and both Plex user defaults.](screenshots/plex-defaults.png)

## Users

Sync accounts from your server or invite a local user. Open a user to review library access and [permissions](FEATURES.md).

![Users with a Jellyfin owner, three other accounts, search, account filters and controls to sync or invite users.](screenshots/admin-users.png)

## Notifications

Configure delivery channels here. On Jellyfin, the owner can also select a private destination for [account recovery codes](INSTALLATION.md#updating-a-jellyfin-server-address).

![Notifications showing Jellyfin account recovery, Email, Pushover and Discord settings.](screenshots/admin-notifications.png)

### What viewers see

Viewers manage their own email under **Preferences**. On Jellyfin, verify an address first, then choose which events and collections to receive email about.

| Verify an address | Choose email notifications |
| --- | --- |
| <img src="screenshots/jellyfin-preferences.png" width="320" alt="Preferences on a phone with an email field and Send code button."> | <img src="screenshots/personal-email.png" width="320" alt="Verified address with email enabled for two events and one collection."> |

## Connections

Review the media server, choose Maintainerr collections and configure optional services. Each installation shows its own server. Radarr and Sonarr add library management for movies and shows respectively. Seerr provides request history.

### Jellyfin

![Connections for a Jellyfin installation with Maintainerr and optional Radarr, Sonarr and Seerr settings.](screenshots/admin-connections.png)

### Plex

Plex installations also support Tautulli for additional playback history and rules that use it.

![Plex and Maintainerr at the top of the Connections page on a Plex installation.](screenshots/plex-connections.png)

## Activity

Search recent account changes, Keeps, notification deliveries and library actions. Choose one or more categories to narrow the results.

![Activity filters and a sample log with a library deletion requiring review.](screenshots/admin-activity.png)

## Jobs

Check when background jobs last ran and when they’ll run again. Use **Run now** for an available job or **Edit** to change a schedule.

![Jobs table with run times, the Jellyfin account access schedule and Run now buttons.](screenshots/admin-jobs.png)

## API keys

Create a separate key for each integration and select only the operations it needs.

![Empty API key list and creation form with an integration name, expiry and allowed operations.](screenshots/admin-api-keys.png)

## API reference

Search endpoints by path, method or scope. The [API guide](API.md) includes examples for both media servers.

![In-app API reference with an example request, scopes and endpoint search.](screenshots/admin-api-reference.png)

## About

Check the installed version, compare it with the latest stable release and read recent changes. The versions shown here are examples from the development preview.

![About with the installed version, update check, recent releases and project links.](screenshots/admin-about.png)

[Setup gallery](SETUP_PREVIEW.md) · [Viewer gallery](PREVIEW.md) · [All guides](README.md)
