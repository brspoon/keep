# Changelog

## 2.40.4 — 2027-01-01

- Update urllib3 to fix a problem that could cause Keep to run out of memory when reading compressed responses from connected services.
- Include security and reliability fixes for OpenSSL, Python, SQLite and Expat. No configuration changes are needed.

## 2.40.3 — 2026-12-30

- Update SQLite to fix a file locking issue that could affect the web app and background worker when they share a database. The image also includes SQLite recovery fixes and two OpenSSL security fixes. No configuration changes are needed.

## 2.40.2 — 2026-12-29

- Update the Docker image to Alpine’s patched musl library for security fixes in network interface discovery and regular expression handling. No configuration changes are needed.

## 2.40.1 — 2026-12-28

- Fix **Not watched by me** skipping TV shows and showing a warning when Plex provides only a TMDB ID.

## 2.40.0 — 2026-12-28

- Filter Manage Library by **Not watched by me** using your Plex account.
- **Never watched** checks everyone’s activity faster, especially in libraries with a long playback history.
- Owners can turn on early release for temporary Keeps in **Admin → General**. Protection can end early when the person who kept a title watches it and the title no longer qualifies for Leaving. This setting is off by default.

## 2.39.4 — 2026-12-28

- Load Leaving and Kept collections together and show title details sooner.
- Show posters sooner and reuse recent artwork lookups.
- Start preparing Manage Library for the owner after Leaving or Kept loads. Reload Library to see changes made in Radarr or Sonarr within the last 30 seconds.
- Keep your place when you go back to Leaving or Kept.

## 2.39.3 — 2026-12-28

- Hide request history on TV seasons and the Seerr refresh instructions in FAQ until Seerr is connected.
- Remove the prompt to connect Radarr or Sonarr when editing Plex accounts without either service.
- Hide jobs for unconfigured services in Admin → Jobs. Keep reminders and delivery available when you use push notifications without email.
- Clarify that every API operation requires a key belonging to the current Keep owner.

## 2.39.2 — 2026-12-28

- Open movie and show details at a consistent size on Leaving, Kept and Manage Library. Scroll through longer descriptions, history and seasons while the title and close button stay in place.
- Show the poster and title right away. Load Keep status and watch history below the description so it stays put while you read.
- Show gold placeholders and progress indicators during longer waits throughout Keep. They stay still when reduced motion is on.

## 2.39.1 — 2026-12-28

- Keep posters and buttons from showing behind Safari’s top bar when scrolling through Leaving, Kept and Manage Library.

## 2.39.0 — 2026-12-28

- Choose email reminders three days before your temporary Keeps expire, when protection ends automatically, or both.
- Send notifications to Discord, ntfy, Telegram, Gotify and outgoing webhooks. Choose events and collections separately for each destination.
- See the latest delivery on each notification card. Review failed or unconfirmed sends in Activity.
- Show dates and times in your local time zone.
- Keep posters out of the pinned header while scrolling. Show the same no-results message across Leaving, Kept and Manage Library.
- Move Seerr request history refreshes to Jobs. Connections still warns you when the history is stale or a refresh fails.

## 2.38.1 — 2026-12-27

- Keep library links visible while scrolling on phones. Line up section headings when jumping between libraries.
- Keep the A–Z bar clear of Filters on desktop.
- Match the Clear filters button inside and outside the panel. Show a Keep note when a search or filter finds no titles.
- Fix an occasional skipped transition in Chrome when returning to Leaving or Kept from Manage Library.
- Fix Never watched results that included movies and shows with recorded plays. Keep checks Plex and, when connected, Tautulli. A partial play or a single episode counts.
- Show storage totals alongside title counts without shifting the cards as sizes load.
- Keep the account menu visible above Leaving and Kept in Safari. Fix flickering when closing Filters and switching pages on mobile.
- Keep Admin tabs and the API reference in place while switching pages. Fix flashing counts and buttons in Chrome.

## 2.38.0 — 2026-12-27

- See how much space the visible titles use in Leaving, Kept, and Manage Library. Check the combined size of selected seasons before deleting them.
- Sort Manage Library by size and filter by file size, status, resolution, date added, your Seerr requests, or titles no one has watched.
- Reduce delays when sorting and scrolling large libraries in Safari. Leaving sorts show known dates while estimates load.
- Search Activity by name, action, title, or recipient and combine categories. Loading older entries keeps your search and filters.
- Hide email options in Preferences until email is enabled and a mail server and sender are set.
- Close the account menu when opening Preferences and return focus to the profile button when you’re done.

## 2.37.0 — 2026-12-27

- Limit Leaving and Kept to the Plex libraries each person can access. Owners can choose libraries for local accounts and match Radarr and Sonarr folders to Plex libraries in Connections.
- Convert a local account to Plex or switch someone who lost Plex access to a local account without losing their Keeps.
- Set up email in Notifications, manage subscriptions in Users and review deliveries in Activity. Existing email subscriptions move to matching accounts.
- After upgrading, follow the dots from the account menu to Admin. Items that need your attention include unmatched subscriptions and library folders Keep couldn’t match automatically.
- Include security fixes for SQLite’s full-text search extension. No database changes are needed for these fixes.

## 2.36.1 — 2026-12-21

- Use the system decimal library when building Python’s socket extension. No installation or configuration changes are needed.

## 2.36.0 — 2026-12-21

- Show Leaving estimates in title details and Manage Library for supported Plex rules without requiring Tautulli. Existing Tautulli settings still apply to rules that use them.
- Use the last episode in season and episode order for Leaving estimates, even when an older episode was added later.
- Show when an unwatched title already qualifies under one of several rules. Withhold estimates when Plex watch history is incomplete.

## 2.35.3 — 2026-12-20

- Add built-in Docker health checks for the web app and digest worker. In Dockhand and other Docker tools, use the image default for both containers. Existing Compose installations need no changes.

## 2.35.2 — 2026-12-20

- Keep the header aligned when switching between the library, Admin, FAQ, and Preferences.
- Show Leaving and Kept counts on every signed-in page. Counts load in the background on pages that don’t already have them.

## 2.35.1 — 2026-12-19

- Give each collection its own full-width section on Leaving and Kept. Cards in small collections now match the size of cards in Manage Library.
- Align names, email addresses, and notification status in the email recipient list.

## 2.35.0 — 2026-12-19

- On phones, Title Details stays in place as it loads. Keep status and watch history appear below the synopsis.
- Choose an Admin section from a dropdown when the tabs don’t fit on screen.
- On title cards, Remove from Kept now matches Seasons. Delete and Delete series have red outlines to distinguish permanent deletion from removing a Keep.

## 2.34.1 — 2026-12-19

- Show a border around Delete, Delete series, and Remove from Kept on title cards so the buttons are easier to spot on touchscreens.

## 2.34.0 — 2026-12-19

- Switch between Leaving, Kept, and Library from the header. On phones, use the A–Z picker to jump through long libraries.
- Choose Keep or Manage Keep from title details when your account has access.
- Preview light and dark themes in Preferences. Review permissions in a two-column layout on larger screens.
- Clear outdated Leaving estimates if a refresh fails and offer a retry.
- Reopen What’s New from FAQ or Admin → About. Dismiss it once per account for each new announcement.

## 2.33.0 — 2026-12-19

- Load older entries in Activity and Recent deliveries without losing your place or changing filters.
- Highlight missing collections and keep your Pushover choices when a save fails.
- Read changelogs in About and open the license and third-party notices on GitHub.

## 2.32.0 — 2026-12-19

- Choose Pushover alerts for new Keeps, removals, extensions and indefinite Keeps. See who made each change and optionally include your own actions.

## 2.31.3 — 2026-12-19

- Speed up sorting by Leaving soonest or Leaving latest. Manage Library now prepares estimates in the background as you browse.
- Update Python’s HTTP client to reject conflicting Content-Length values in responses.

## 2.31.2 — 2026-12-18

- Add an optional “Buy me a coffee” link under Admin → About for one-time contributions through GitHub Sponsors.

## 2.31.1 — 2026-12-18

- Speed up Manage Library by loading movie and show lists in parallel. Avoid waiting for database writes when there are no expired sign-in records to remove.

## 2.31.0 — 2026-12-18

- Sort each section in Manage Library by Leaving soonest or Leaving latest. Titles already in Leaving come first, followed by titles that may qualify next. Switch back to Title A–Z to use the alphabet shortcuts.
- Show Leaving estimates for more TV shows when Plex lacks a TVDB ID and a unique TMDB match is available.

## 2.30.11 — 2026-12-15

- Allow more time for Radarr and Sonarr deletions on slow storage with `KEEP_DELETE_TIMEOUT` and `KEEP_DELETE_BUDGET`. The defaults remain 20 seconds per DELETE request and 60 seconds overall.
- Show which deletion step timed out so you can check the files or title record before retrying.

## 2.30.10 — 2026-12-15

- Update the container to Python 3.14.11, which includes security fixes for cookie handling and hashing.

## 2.30.9 — 2026-12-04

- Update the container to OpenSSL 3.5.10 using Docker's signed packages.

## 2.30.8 — 2026-11-25

- Update Expat to 2.11.0 with XML parser security fixes.
- Apply OpenSSL security backports, including a DTLS fix.
- Apply Python security fixes for cookie handling, IMAP STARTTLS, certificate hostname checks, and archive commands.

## 2.30.7 — 2026-11-13

- Prevent deletion of kept titles when their title or year differs between services.
- Remove deleted titles from Leaving immediately.
- Delete media files before removing titles from Radarr or Sonarr, and report incomplete deletion when files remain.

## 2.30.6 — 2026-11-12

- Restore missing artwork on Leaving when Maintainerr has a poster but its collection artwork is empty.
- Include upstream OpenSSL security fixes.

## 2.30.5 — 2026-11-07

- Update zlib to 1.4 with upstream compression-library fixes.

## 2.30.4 — 2026-11-03

- Avoid failure and recovery alerts for short-lived background job interruptions. Persistent failures still alert.
- Update SQLite to 3.54.1 to enforce expression-depth limits.

## 2.30.3 — 2026-11-02

- Update Expat to 2.10.0 to fix XML parser edge cases and use upstream CDATA handling.

## 2.30.2 — 2026-11-01

- Update Python and fix hostname and service port handling.

## 2.30.1 — 2026-10-28

- Apply Python and urllib3 security fixes for HTTP response lengths and chunk sizes.

## 2.30.0 — 2026-10-24

- Add email and Manage Library defaults for new Plex users in Admin → General, scoped to their verified shared libraries.
- Match shared Plex libraries automatically and preserve existing permissions and email opt-outs.

## 2.29.1 — 2026-10-24

- Keep email addresses readable and searchable after the Users list refreshes behind Cloudflare.

## 2.29.0 — 2026-10-24

- Discover Plex server users before their first Keep sign-in and link their Seerr requests by Plex ID.
- Add Sync Plex users to Admin → Users. Preserve custom names and permissions, and use Plex usernames when no display name is set.

## 2.28.0 — 2026-10-24

- Let the owner set temporary Keep duration to 1–365 days in Admin → General. New Keeps and extensions use the setting; existing expiration dates and extension availability stay unchanged.

## 2.27.6 — 2026-10-24

- Show update status beside the installed version on About and keep successful checks green.
- Make About buttons and account menu hover states visible in light mode.
- Show display names first on Users, with Plex usernames in account details.

## 2.27.5 — 2026-10-23

- Apply upstream Python archive-extraction and Expat XML-parser security fixes in the container.
- Update trusted certificate authorities for HTTPS connections to match the current certifi release.

## 2.27.4 — 2026-10-22

- Update the container's C library with the vendor's regular-expression security fix.
- Update trusted certificate authorities for HTTPS connections and email delivery after the emSign security incident.
  Email servers whose certificates rely only on retired emSign roots need an updated certificate chain.

## 2.27.3 — 2026-10-19

- Match titles to Plex by TMDB or TVDB ID so different title spellings no longer prevent Leaving estimates. Keep estimates unavailable when the match is ambiguous or library data is incomplete.

## 2.27.2 — 2026-10-14

- Collapse Events and Collections in Preferences and show selection counts. Keep Save and Cancel visible while scrolling the settings.

## 2.27.1 — 2026-10-14

- Move the Notifications summary to the top and keep Email and Pushover settings collapsed until opened. Show provider setup status and delivery review notices above email recipients.
- Use the shared confirmation banner for success and error messages on Notifications.
- Keep Save buttons available when an unsaved-changes confirmation is canceled.

## 2.27.0 — 2026-10-14

- Remove the host maintenance helper and the in-app Install update and Restart controls. About still checks for releases and links to the manual Docker upgrade guide.
- If you enrolled the helper, finish or recover pending work and stop its host service before upgrading through Docker. Keep preserves earlier recovery records and refuses to start with unfinished or inconsistent state.

## 2.26.2 — 2026-10-13

- Fix saving appearance and email preferences.
- Move Pushover settings to Admin Notifications and make Pushover available only to the owner. Other users can receive Leaving summaries and seven-day reminders by email.
- Keep desktop letter navigation below the header and within short windows.
- Refresh release information after an upgrade and recover maintenance controls automatically when the helper becomes available.

## 2.26.1 — 2026-10-13

- Simplify desktop letter navigation and hide it for short collections. Remove the mobile scroller to give posters more room.
- Use more space for library grids on wide screens and close the gap beneath sticky navigation.
- Make Admin layouts, status colors, and action notifications consistent.
- Fix notification checkbox click areas and Save buttons flashing during page load.
- Remove completed maintenance snapshot containers while preserving recovery files. Update the optional host helper to receive this fix; updating the app image alone does not update the helper.

## 2.26.0 — 2026-10-12

- Add Admin Notifications with email and Pushover settings, test notifications, and delivery history.
- Let users choose notification channels, events, and collections in Preferences. The owner can also receive connection, job, and update alerts.
- Keep uncertain deliveries for review without pausing other recipients or channels.
- Add Install update and Restart controls on About for installations with the optional Linux maintenance helper.

## 2.25.0 — 2026-10-11

- Add letter navigation to Manage Library, Leaving, and Kept, with a desktop side index and a mobile drag handle that follow searches and filters.
- Add an Admin About page with update checks, recent releases, support links, and copyable diagnostics.
- Remove the note at the bottom of Jobs.

## 2.24.0 — 2026-10-11

- Expand the API reference with authentication guidance, response examples, and copyable requests.
- Add collection-specific media details and exact Plex, TMDB, TVDB, and IMDb ID filters, with available Keep and Leaving metadata.
- Add an owner-only API endpoint for recorded worker and job status.
- Use consistent search fields and clear buttons throughout Keep.

## 2.23.3 — 2026-10-07

- Update the container's Python and zlib packages with vendor security fixes.

## 2.23.2 — 2026-10-06

- Ensure the container uses the patched zlib library for normal Python operations.
- Update the container's Werkzeug dependency to 3.1.9.
- Update the container base and replace OpenSSL and Expat with fixed releases.
- Allow clean image scans to pass when expired security exceptions are unused; continue blocking findings that need an expired exception.

## 2.23.1 — 2026-10-05

- Clarify that Leaving updates follow Maintainerr's configured rule schedule.
- Remove installation-specific maintenance tools and contributor branch restrictions from the public repository.

## 2.23.0 — 2026-10-05

- Count down the next run time on Jobs in real time.
- Add pull to refresh on mobile pages.

## 2.22.1 — 2026-10-05

- Clarify configurable job schedules, API media fields, and backup verification on Linux and macOS.
- Make source archives and checksums immutable for future GitHub releases.

## 2.22.0 — 2026-10-04

- Add Run now controls, queued and running feedback, and frequency editing for recurring account, reminder, Seerr history, and connection jobs.
- Preserve manual requests and job frequencies across restarts, recover job status after temporary database write failures, and announce completed or failed attempts to screen readers.
- Remove the background worker status bar from Jobs and keep schedule, next run, and recent results beside each job.
- Show matching user names for email recipients and include their names in Email page searches.

## 2.21.6 — 2026-10-04

- Adopt the gold media-case Keep logo across the app, setup and admin pages, empty states, browser and mobile icons, emails, and repository branding.
- Give the logo more presence on app pages, add a shorter banner to the repository overviews, and use a compact email header that follows the message theme.
- Embed the logo in email messages so it displays without fetching a remote image.
- Remove the native beveled edge from the Plex sign-in button while retaining visible keyboard focus.
- Show recipient validation inside Email admin and use a themed page for missing URLs, preserving validation rules and API error responses.

## 2.21.5 — 2026-10-04

- Open title details immediately with the existing card artwork and title, and load optional watch history and Leaving estimates separately from the main details.
- Remove redundant Keep inventory checks from title details while retaining fresh membership and permission checks.
- Hide empty collection sections and their jump links across Leaving, Kept, and Manage Library, including My Keeps, search filters, and removal of the last title; show a single helpful empty state when nothing remains.
- Sort Leaving and Kept titles alphabetically to match Manage Library.
- Keep the selected All Keeps/My Keeps control yellow in both appearances, and match Delete series to the other delete buttons.
- Add the sign-in screenshot to the repository gallery.

## 2.21.4 — 2026-10-03

- Use a bounded email-address check for local accounts, recipients, and preferences.
- Harden mobile Activity filter links against unsafe URLs.
- Clarify recovery credentials and update versioned installation examples.

## 2.21.3 — 2026-10-03

- Disable setup completion until the required settings are saved, with a checklist identifying missing Plex, Maintainerr, collection, or enabled email configuration before live verification.
- Match setup links to Keep's shared theme controls, including hover highlights and visible keyboard focus in light and dark mode.
- Report SMTP authentication failures cleanly when a username is configured without a saved password, while retaining support for unauthenticated relays.
- Add an owner-only Return to Setup button while initial setup is unfinished, preserve saved service configuration, and explain how to use the installer-provided setup code.
- Show platform-specific installation commands or official setup links when prerequisites are missing, without installing tools or changing Docker permissions automatically.
- Add the Keep logo and official prerequisite links to the README, and clarify the browser setup steps and required service verification in the installation and Docker Hub guides.

## 2.21.2 — 2026-10-03

- Apply the Python 3.14 temporary-directory correction and additional permission-recovery guards; verify that cleanup preserves files outside the temporary tree.
- Simplify contribution and confidential security-reporting guidance.
