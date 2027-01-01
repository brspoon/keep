# Seerr integration and deletion permissions

Keep uses Seerr request history to show who requested a title and to limit
requester-based library deletion. A recorded request is historical attribution;
it does not prove that the request caused a download.

## Set up Seerr

1. Under **Admin → Connections**, save the Seerr address, any reverse-proxy base
   path, and API key. `SEERR_URL` and `SEERR_API_KEY` environment overrides take
   precedence over values saved in Keep.
2. Test the connection. Keep checks the authenticated identity and access to all
   requests and users.
3. The `keep-digest` worker imports history on its next 30-second check, then
   every 15 minutes by default. Under **Admin → Jobs**, find **Seerr request
   history** to change the frequency or select **Run now**. If the worker is
   unavailable, including on web-only installations, select **Refresh now**
   there to import history directly. History becomes stale after 24 hours.
4. Keep matches Plex and Jellyfin accounts by their respective server user IDs.
   Under **Admin → Users**, the owner
   can link local Keep accounts to Seerr accounts. Duplicate or conflicting
   matches stay unlinked. Changing the Seerr connection requires a new refresh
   and relinking local accounts.

## Jellyfin user discovery

Keep refreshes Jellyfin accounts every ten minutes by default. Use **Admin →
Users → Sync Jellyfin users** for an earlier refresh. Seerr must report the
matching Jellyfin user ID for automatic attribution. A matching display name
or email alone cannot establish who requested a title.

Keep verifies the user’s library access and the title’s location in the
corresponding Radarr or Sonarr folder. See [Jellyfin account access](INSTALLATION.md#jellyfin-accounts-in-the-preview)
and [library deletion permissions](#library-deletion-permissions).

## Plex user discovery

Keep's background worker discovers accepted users with library access to the
configured Plex server during its account access sync, every 15 minutes by
default. The owner can change the frequency under **Admin → Jobs**, or choose
**Sync Plex users** under **Admin → Users**. The button queues the same
background job; the Users list updates automatically when it finishes.
A running worker and a configured Plex connection are required.

Users can be linked to Seerr by their exact Plex ID before signing in to Keep.
Imported profiles show **Never signed in** until their first Keep login. Custom
Keep display names and full names are preserved; a Plex username supplies the
public name when no display name has been set. Unlinked requesters remain
unlinked; Keep does not match names or email addresses or display private Seerr
labels as requester names.

Discovery gives new profiles basic Keep access. Under **Admin → General → Plex
users**, the owner chooses whether new users also receive email and Manage
Library access for their verified shared libraries. Both defaults start enabled;
changing them affects future users. Indefinite Keeps, management of other users'
Keeps and Delete any title remain separate permissions. Only the owner can manage API keys.
Existing permissions, email opt-outs, and manual account disables remain intact.
Pending invitations, users shared only with another
server, and unverified identities are not imported. A failed or incomplete
Plex check leaves the previous profiles unchanged; existing Plex access leases
still apply.

### Email and Manage Library defaults

Keep reads explicit Plex library shares and matches them to Manage Library folders
and notification topics automatically. Verified Plex library paths identify
Radarr/Sonarr folders; exact Maintainerr library IDs identify email topics.
Each media folder needs a unique Plex library match covering the whole folder.
Ambiguous or unverified matches do not grant automatic access. The owner can
review folders under **Admin → Connections → Radarr** or **Sonarr** and choose
a matching Plex library or **Exclude from mapping**.

Automatic email follows only matched topics within the user's shared libraries;
each title is checked again before sending, including queued digests. Users can
turn email off in Preferences. Changing their Plex email address preserves that
choice. Duplicate addresses receive no automatic email and never combine two
users' library access.

Automatic defaults wait when Plex access, library matches, or sharing restrictions
cannot be verified. They never override a disabled account. Manage Library still
requires current Seerr request history and permits only exclusive-request movies
and TV seasons unless the owner separately grants Delete any title. Kept titles
remain protected.
Library verification is valid for 30 minutes. Keep the Plex account access job
at its default 15-minute interval or shorter when using automatic defaults.
After verification expires or a check fails, automatic access and scoped email
wait for a successful refresh; saved permissions and preferences are retained.

Changing a General default does not reset existing permissions, configured
recipients, or opt-outs.
On Users, **Follow Plex library access** keeps automatic access in sync; turn it
off to choose and save manual permissions instead.

## Request details

Open a title's details from Leaving, Kept, or Manage Library to see request
history. Requesters do not appear on browsing cards. Keep matches movies by
TMDB ID and series by TVDB ID, never by title, name, or email. Approved or
completed requests can identify requesters; pending, declined, failed, missing,
or ambiguous history does not establish ownership. Keep displays linked Keep
display names or media server usernames. Private Seerr account labels stay hidden.

Season details distinguish availability from request history. A downloaded
season without recorded history says **No request recorded**, not **Requester
unknown**. Missing account links, requests without season scope, pending
requests, and stale or unavailable history remain distinct. Empty seasons with
no request are omitted only when the current snapshot has explicit season
scope and download counts are known.

Details show runtime when available and the current Keep protection. A failed
protection lookup displays unavailable status. Open the title from Leaving or
Kept for Keep actions, or from Manage Library for permitted deletion and season
controls. The same actions remain available on the cards.

## Library deletion permissions

All library access is limited to libraries selected by the owner.

- Requester-restricted accounts can delete only a movie requested exclusively by
  their unambiguously linked Seerr account, with at least one approved or
  completed request. Another requester in any status or quality variant makes
  the title shared. Restricted inventory omits ineligible titles, including on
  direct details and artwork requests. Stale or unavailable history hides it.
- **Delete any title** is a separate owner-managed permission. It permits shared
  or unknown movies and whole-series deletion without depending on Seerr, but
  does not bypass active Keeps or library selection. This permission defaults
  off for new accounts; upgrades preserve existing library grants without
  granting this override.
- Before restricted deletion, Keep fetches a fresh, bounded, complete request and
  user snapshot from Seerr with a 20-second budget. Partial visibility, missing
  IDs or history, ambiguous links, and service failures deny deletion. The saved
  browsing snapshot never authorizes a deletion.
- After network verification, Keep rechecks account and session status,
  connection settings, library grants, account links, media identity, and Keep
  protection. An incomplete protection check blocks deletion. Leaving and Kept
  remain shared browsing views.

## Delete selected seasons

A season request never grants whole-series deletion rights. Restricted accounts
can select only eligible downloaded seasons; elevated accounts see all downloaded
seasons and retain a separate whole-series action.

Eligibility requires the exact TVDB series ID and explicit season number,
including Specials (season 0), with approved or completed request and season
status. Another requester in any status or quality makes the season shared.
A series request without explicit season scope denies restricted deletion.

Keep reads a fresh Sonarr episode and file inventory, counts multi-episode files
once, and rejects orphan files, cross-season mappings, duplicate IDs, or
inconsistent inventories. A signed ten-minute preview binds the account/session,
connection, library, series, and file/episode fingerprints. Posted paths, file
IDs, and ownership claims are not trusted; changes require a new preview.

After a separate deletion confirmation, Keep revalidates live request history
unless the account has elevated permission, active Keeps, access, and file
identity. It unmonitors only selected seasons and their episodes, including
missing episodes, verifies that state, and rechecks files and access before
removing the selected file IDs. The series, unselected seasons, Seerr requests,
and unrelated settings remain intact. Sonarr operations share a 60-second budget;
timed-out writes are not retried automatically.

A whole-series Keep blocks every season's deletion, including for the owner.
Keep mutations, expiry, and deletion share a nonblocking cross-process file lock.
Competing browser writes receive a busy response; expiry work retries later and
rechecks renewed or indefinite protection.

Verification rereads the inventory after deletion. A partial or uncertain outcome
requires a reload. Monitoring may already be off after a failure; Keep does not
restore it automatically because doing so could download removed files again.
Queued downloads and later requests can still add files. Independent services
cannot provide an atomic transaction, so an external administrator can change
state between the final check and a write.

## Seerr availability updates

After confirmed movie, series, or season deletion, Keep queues Seerr's **Media
Availability Sync** job. This is Keep's only Seerr write: it triggers the job
without creating, modifying, cancelling, or deleting requests, changing its
schedule, or directly editing availability. Keep does not force a media server rescan.

The worker coalesces deletions for 30 seconds and waits while the job is running.
Pending work survives restarts; transport and API failures retry with backoff
from one minute to one hour. A deletion arriving during dispatch gets a later
pass. Changing the connection discards its old queue. Failed or unconfirmed
media deletions do not enqueue a sync. Seerr must allow its settings/jobs API;
acceptance of the trigger does not establish completion of Seerr's job. A sync
failure leaves the successful media deletion intact.

## Implementation and testing

History reads use GET requests without redirects or credentials in query strings.
Refreshes allow at most 100 pages per endpoint, 4 MiB per response, and a
60-second deadline. Incomplete or unstable pagination fails the refresh.
SQLite snapshot replacement is atomic; a failed refresh retains the previous
snapshot and marks it unavailable. Manual and automatic refreshes share a
cross-process lock. Failed attempts retry after 1, 2, 4, 8, 16, 32, then 60 minutes;
schedules and failures survive restarts. Credentials and response bodies are not
logged. Persisted attribution contains IDs, statuses, quality flags, seasons,
and owner-only account labels.

Browsing metadata uses a 60-second, 128-entry process-local cache scoped to the
connection and database; collection membership is checked before access. Library
details reuse their fresh inventory. Dialogs, Keep protection, and requester
history are not cached in that metadata cache. Deletion authorization stays live.

Relevant upstream contracts are Seerr's `server/entity/User.ts`,
`server/entity/SeasonRequest.ts`, `server/routes/user/index.ts`,
`server/routes/request.ts`, and `server/lib/permissions.ts`; and Sonarr's
`Sonarr.Api.V3/SeasonPass/SeasonPassController.cs`,
`Sonarr.Api.V3/EpisodeFiles/EpisodeFileController.cs`, and
`Sonarr.Api.V3/Episodes/EpisodeController.cs`.

Use synthetic accounts and disposable media for tests. Check exclusive and
shared requests, unlinked accounts, manual imports, season scopes, and outages.
For deletion checks, verify the intended files and monitoring state while other
seasons remain unchanged. Automated tests do not establish real-provider
behavior for every deployment. See [development testing](DEVELOPMENT_TESTING.md).
