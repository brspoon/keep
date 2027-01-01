# Features, accounts, and permissions

Keep helps the people using your Plex or Jellyfin server protect titles they still plan to watch and make room by removing media they no longer want. Explore [server setup](SETUP_PREVIEW.md), the [viewer gallery](PREVIEW.md) and [Admin settings](ADMIN_PREVIEW.md).

## Who can use Keep?

- **Plex sign-in:** viewers must have access to the Plex server selected by the Keep owner. Having a Plex account alone does not grant access to Keep. The owner establishes the installation using the Plex account that owns that server.
- **Jellyfin sign-in** — The administrator who completes setup owns Keep. Other accounts sign in with Quick Connect or a password. Keep verifies their access to the selected server and shared libraries. With email delivery enabled, users can verify an address and opt in under **Preferences**.
- **Local Keep accounts:** the owner can create accounts that sign in with an email address and password without a media server account. A local Keep account does not grant server access or playback rights.
- **Owner-controlled access:** there is no public self-registration for local accounts. The owner can disable accounts and control their Keep and library permissions.

Keep periodically rechecks Plex server access. Non-owner Plex accounts need current verification; if it expires, viewers may need to sign in with Plex again. These checks do not promise immediate detection of a change made in Plex. Local accounts use their separate owner-managed access.

## Leaving and Kept

**Leaving** and **Kept** follow each viewer’s library access. Keep checks the libraries shared with the signed-in Plex or Jellyfin account. For local users, the owner selects at least one library in **Admin → Users**. Changing library access preserves existing Keeps.

**Leaving** shows titles in the Maintainerr collections selected by the owner. Countdown badges show the time before possible removal. A title's details can show its current status, request history, and watch information when the relevant integrations and data are available.

Choose **Keep** to protect a title from scheduled removal. You can also start a Keep or manage an existing one from title details when the same action is available on the card. A temporary Keep lasts 30 days by default. The owner can choose **1–365 days** under **Admin → General**. New temporary Keeps, extensions, and changes from indefinite to temporary protection use the current duration. Saving a different duration does not change existing expiry dates or extension availability.

**Automatically release temporary Keeps after watching** is off by default. The owner can turn it on under **Admin → General → Keep duration**. It applies to existing and new temporary Keeps. Only qualifying plays by the person who kept the title count, after both the start of that Keep and the latest time the setting was enabled. Turning it off stops early release. Extending a Keep still works as usual.

The Temporary Keeps job checks playback and asks Maintainerr to test the current rules while protection is still in place. One episode can be enough for a show with an inactivity rule. If another rule still selects the show, it stays protected. Supported playback rules use the connected media server and Maintainerr. Tautulli rules use the collection’s watched percentage override or Tautulli’s watched status. Keep leaves protection on its existing schedule if it cannot verify the viewer, playback, exclusion or rule results. This includes local accounts, unsupported rules and versions of Maintainerr that lack detailed rule tests. Indefinite Keeps are unaffected.

On **Kept**, switch between **All Keeps** and **My Keeps**. Returning to Kept starts with All Keeps. See who protected each title, when protection expires, and use **Manage Keep** to extend it when available. The owner can grant indefinite protection and permission to manage other people's Keeps.

When a temporary Keep expires, or someone removes its protection, the title may qualify for Leaving again under the library's rules. **Removing a Keep does not delete the title or its files.** Leaving and Kept are shared browsing views; deletion access is controlled separately.

On desktop, use the side index to jump to a title in a long collection. It follows search results and the My Keeps filter, and hides for short collections. **#** includes titles beginning with numbers or other characters. Mobile browsing uses normal scrolling, search, and collection shortcuts.

## Leaving estimates

Open **Title Details** to see when a title may qualify for Leaving if nothing changes. Maintainerr checks the rules on its own schedule. Once the title appears in Leaving, the countdown shows time until possible removal.

Each rule can use a different source. A date-only rule needs no watch history. For a rule based on server activity, another viewer’s playback can affect the estimate. Marking an episode played can change its watched status without creating a recorded play.

Suppose a movie qualifies 180 days after it was added to the library and 90 days after its last view. If it reaches those milestones in 10 and 30 days, Keep shows 30 days because both conditions must be met. When several alternative sets of conditions apply, Keep shows the earliest date any complete set can qualify.

If Keep can’t verify a title, its rules, or the required history, the estimate may be unavailable. Missing history doesn’t mean nobody watched. See [Leaving estimate setup](INSTALLATION.md#leaving-estimate-setup) for supported rules and troubleshooting.

## Manage Library

Manage Library uses Radarr and Sonarr to show downloaded media, file sizes, and available cleanup actions. The owner must grant deletion capability and access to specific libraries before a viewer can use it. In Manage Library, the same permitted actions appear on the browsing card and in [title details](PREVIEW.md#show-details).

Leaving, Kept, and Manage Library show a count and storage total for each library. Search, My Keeps, and filters update the totals. A missing file size makes the total unavailable. Selecting TV seasons also updates the season count, episode count, and combined size in the deletion preview and confirmation.

**Largest first** and **Smallest first** sort within each library. For shows, Keep counts the combined size of downloaded episodes. Use **Filters** with any sort order or search. Clear filters leaves the search and sort in place.

- Enter a minimum or maximum in GB, or both. **Date added** uses the date the movie or series was added to Radarr or Sonarr, regardless of when new episodes arrived.
- Select one or more statuses or resolutions. A title can match any choice in a group and must match each selected group. **Neither** means outside Leaving and Kept. A show matches if any downloaded episode has the chosen resolution. **SD** includes 576p and below. Files without a recognized resolution stay visible when no resolution is selected.
- **Requested by me** includes shared requests when Keep can verify your Seerr link. This option stays hidden for accounts limited to their own requests. It does not change deletion rights.
- **Not watched by me** checks your media server account when you select the filter. Someone else’s play does not hide a title. Keep omits titles whose watch status it cannot verify. It applies to the titles currently visible in Manage Library on Plex or Jellyfin. A profile’s lifetime watch history can include titles no longer in those libraries.
- **Never watched** checks playback across accounts. On Plex it also checks Tautulli when connected to the same server. Even a partial play counts. Playing one episode excludes the entire show. Keep excludes titles it cannot verify. Resolution and watch history are checked on demand.

Choose **Leaving soonest** or **Leaving latest** to sort each library by date. Titles in Leaving come first, followed by estimated qualification dates, temporary Keeps by expiration, indefinite Keeps, and titles without estimates. Changing direction reverses dates within each group.

When sorting by title, use the side index on desktop or the **A–Z** picker on phones to jump through a long library. Search narrows the available letters. Sorting by date hides the index and picker.

- **Requester-restricted access:** viewers can delete movies or downloaded TV seasons requested exclusively by their verified Seerr account. Shared, ambiguous, stale, or unavailable request history does not establish deletion rights. Local accounts need an explicit owner-managed Seerr link.
- **Delete any title:** this separate permission allows deletion of other titles within granted libraries, including whole series, without relying on Seerr request ownership. Restricted season access does not grant whole-series deletion rights.
- **Protection and confirmation:** active Keeps block deletion, including for the owner. Deletion requires confirmation and fresh permission and protection checks. Deleting media permanently removes its files; selected-season deletion leaves the series and other seasons in place.

See [Seerr setup and deletion policy](seerr-attribution.md) for request matching, season eligibility, and deletion limits.

## Connections and what they enable

| Connection | Required? | What it provides |
| --- | --- | --- |
| Plex or Jellyfin | One | Choose the server connected to Maintainerr. It provides sign-in, library access and title identity. |
| Maintainerr | Yes | Leaving and Kept collections, cleanup rules, and Keep protection. |
| Radarr | Optional | Movie inventory and movie deletion in Manage Library. |
| Sonarr | Optional | Show inventory, season cleanup, and authorized whole-series deletion. |
| Seerr | Optional | Request history and verified requester-based deletion access. Linking an account alone does not grant deletion permission. |
| Tautulli | Optional on Plex | Additional playback history for Never watched and watched percentages for rules that use Tautulli. Supported Plex rules work without it. |
| SMTP/email | Optional | Invitations, password resets, and Leaving email summaries. With email disabled, the owner can share private account setup/reset links. |
| ntfy | Optional | Choose topics, priorities, events and collections on ntfy.sh or a self-hosted server. |
| Telegram | Optional | Send formatted bot messages with posters and links to private chats, groups and channels. |
| Gotify | Optional | Set a default priority and a separate priority for connection and job failures per application. |
| Outgoing webhooks | Optional | POST JSON to multiple endpoints with optional authentication headers and custom payloads. |
| Discord | Optional | Send alerts to multiple channels with independent events, collections and username settings. |
| Pushover | Optional | Owner-only Leaving summaries, reminders, and operational alerts, configured in Admin Notifications. |

Your media server and Maintainerr must already be running and reachable from Keep. Optional connections enable their associated features; forecasts require supported rules and verifiable media/watch data. See [installation and configuration](INSTALLATION.md) for setup.

## Notifications and personal preferences

Viewers can turn emails on or off and choose collections in Preferences. Choose Leaving summaries, seven-day reminders, or both. Keep sends new-entry summaries and reminders when titles have seven days or less remaining; missed updates can make a reminder arrive later. Kept titles are excluded from Leaving emails. For your own temporary Keeps in the collections you follow, choose **3-day Keep reminders**, **My Keeps expired**, or both. The second email arrives only when protection ends automatically. Preferences also provide system, light, and dark appearance choices.

In **Admin → Notifications**, the owner sets up and tests email, Pushover, Discord, ntfy, Telegram, Gotify and outgoing webhooks. Each card shows the latest delivery attempt in your local time. **Last sent** means the provider accepted the message. Manual tests leave this timestamp unchanged. Only the owner can configure non-email destinations. Each Discord channel, ntfy topic, Telegram chat, Gotify application and webhook has its own events, collections and optional username setting. Use **Admin → Users** to manage each account’s email subscription. Check **Admin → Activity → Notification deliveries** for past deliveries and any messages that need review.

Under **Temporary Keeps**, the owner can choose alerts three days before a Keep expires and when protection ends automatically. Both start off, follow the selected collections and include the owner’s Keeps. These choices are independent of personal email reminders.

The owner can opt into connection failures and recovery, failed jobs and recovery, and available Keep updates. These events are unavailable to other accounts. A failed connection alert follows two failed automatic checks. Notifications use recorded results; they do not start extra service checks.

Job failures appear in **Admin → Jobs** immediately. Keep alerts only when distinct runs fail repeatedly and the failure lasts at least five minutes. Short interruptions that recover before an alert qualifies stay quiet. Recovery alerts go only to recipients whose failure alert was accepted by the notification provider.

An uncertain delivery stays available for review while other destinations continue. The owner can discard it or explicitly resend it after acknowledging that a duplicate is possible. A successful send records provider acceptance; it does not confirm inbox or device delivery.

## Owner controls and API access

The owner manages accounts, indefinite-Keep and Keep-management permissions, deletion capabilities, library grants, and Seerr account links. Under Admin, the owner also manages selected Maintainerr collections, service connections, email subscriptions, jobs, and activity records.

In **Admin → Activity**, search names, actions, titles and notification recipients across the full history. Choose one or more categories to see matching entries from any of them. **All activity** clears the category selection. Loading older entries keeps the search and categories.

On Jellyfin, **Admin → Users → Sync Jellyfin users** refreshes the directory. New users follow verified shares. The owner can limit access further. **Admin → General** offers a Manage Library default when Radarr or Sonarr is configured. A user's library access must also match the manager folder. Jellyfin users choose their own email subscriptions.

Plex account sync discovers users with verified library access to the selected
server before they sign in to Keep. **Admin → Users → Sync Plex users**
queues a sync through the worker. Imported users show **Never signed in** and
receive basic Keep access. **Admin → General → Plex users** controls whether
new users also receive email and Manage Library access for their verified shared
libraries. Both defaults start enabled; changing a default affects future users.
Keep automatically matches verified Plex library paths to Radarr/Sonarr folders
and uses exact Maintainerr library IDs for email topics. Unverified or ambiguous
matches do not grant automatic access.
Automatic access follows Plex sharing changes. Manage Library retains the
exclusive-request deletion rules and Kept protections; indefinite Keeps,
management of anyone's Keeps, and Delete any title remain separate permissions.
Existing permissions and email opt-outs are preserved. Queued automatic emails
recheck each title's Plex library before sending.
When upgrading, Keep pauses enabled subscriptions that do not match exactly
one account. Users can opt in again in Preferences. Follow the dots on the
account menu, Admin and the affected tab to find items marked **NEEDS REVIEW**.
Only the owner sees these indicators.

In **Admin → Users**, the owner can resolve a matching Plex sign-in by keeping
the local account or converting it to Plex. A Plex account can be converted
to a local account after it loses server access. Both conversions preserve Keeps.

Seerr requester names use the linked user's display name, falling back to their
Plex username. Custom names and existing access choices are preserved.

**Admin → Jobs** shows each job's schedule, next run, and latest result. **Run now** queues an available job to run shortly. **Edit** changes the frequency of Plex or Jellyfin account access checks, title reminders, Seerr request history refreshes, and service connection checks. Lifecycle tasks such as temporary Keep expiry, reminder reconciliation, and cleanup keep their fixed schedules. Running notification delivery still respects recipient preferences and the quiet period; it does not resend completed deliveries.

**What’s New** opens when Keep has a new feature announcement for your account. Once you dismiss it, that choice carries across devices. Maintenance updates keep the same announcement. Reopen it from **FAQ** or, as the owner, from **Admin → About**.

**Admin → About** shows the installed version, the latest published stable release, recent releases, and project links. Keep checks for updates every six hours; **Check for updates** queues a check through the background worker. Failed or stale checks keep the last known release visible and do not claim Keep is up to date. **Copy diagnostics** includes versions, platform, worker status, and whether connections are configured, without credentials, server addresses, or account details.

Only the current owner can manage API keys, and only keys belonging to that owner can access the API. Scopes let an integration read selected Leaving and Kept collections, manage Keep protection, or check worker and job status. Keys cannot grant extra account permissions, administer Keep, or delete media files. See the [API guide](API.md) for endpoints, scopes, expiry, and retry rules.
