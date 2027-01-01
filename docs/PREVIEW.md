# Preview

[Setup gallery](SETUP_PREVIEW.md) · [Admin gallery](ADMIN_PREVIEW.md) · [All guides](README.md)

These screenshots show real movies and TV series with sample accounts, viewing activity, and removal dates. Poster artwork comes from [TMDB](https://www.themoviedb.org/) and belongs to its respective owners. Titles, libraries, and available controls depend on the owner's configuration and your permissions. See [features, accounts, and permissions](FEATURES.md) for how these features work, or return to the [project README](../README.md).

## Sign in

Keep shows the sign-in method for the server selected during setup. On either installation, viewers with a local Keep account can sign in with their email address and password.

### Plex

Use a Plex account with access to the selected server.

![Keep's sign-in page in dark mode, with a Sign in with Plex button, email and password fields for household sign-in, and a password recovery link.](screenshots/login.png)

### Jellyfin

Use **Quick Connect** or your Jellyfin username and password. To use Quick Connect, enter the code shown in Keep from your signed-in Jellyfin profile.

![Sign in with Jellyfin or use a local Keep account.](screenshots/jellyfin-login.png)

<img src="screenshots/jellyfin-quick-connect.png" alt="Jellyfin Quick Connect on a phone, waiting for approval of a sample code." width="320">

## Leaving

Browse titles scheduled to leave your library, search your selected collections, and choose **Keep** for something you still plan to watch. The day badges show the time before possible removal.

### Dark mode

![Keep's Leaving page in dark mode, with collection shortcuts, search, movie posters, removal countdowns, and Keep buttons.](screenshots/leaving.png)

### TV shows

![TV shows leaving Jellyfin with countdowns for American Horror Story, Game of Thrones and Stranger Things.](screenshots/leaving-shows.png)

### Light mode

This Plex library uses the same countdowns and Keep controls as the Jellyfin library above.

![Keep's Leaving page in light mode, with collection shortcuts, search, movie posters, removal countdowns, and Keep buttons.](screenshots/leaving-light.png)

### On your phone — dark mode

Browse the same Leaving collections on your phone, with search, removal countdowns, and Keep buttons arranged for a smaller screen.

<img src="screenshots/leaving-mobile.png" alt="Keep's Leaving page on a phone in dark mode, with collection shortcuts, search, two movie cards, removal countdowns, and Keep buttons." width="390">

## Title details — dark mode

When available, choose **Keep** or **Manage Keep** from the title dialog. A title's details bring together its runtime, synopsis, Keep status, and available request history. When enough information is available, Keep can also estimate when it may qualify for Leaving if nothing changes.

![Keep's title-details dialog in dark mode, showing Back to the Future Part II, its Leaving status, synopsis, request history and Keep button.](screenshots/title-details.png)

## Choose protection

A temporary Keep gives you more time to watch. Its duration defaults to 30 days and can be changed by the owner in **Admin → General**. When the owner allows it, you can instead protect a title indefinitely until its Keep is removed.

### Dark mode

![Keep's protection dialog in dark mode, offering Keep for 30 days, Keep indefinitely, and Cancel.](screenshots/choose-protection.png)

### Light mode

![Keep's protection dialog in light mode, offering Keep for 30 days, Keep indefinitely, and Cancel.](screenshots/choose-protection-light.png)

## Kept — dark mode

See protected titles, who kept them, and how long their Keeps last. Switch between **All Keeps** and **My Keeps**, manage protection when permitted, or remove a Keep. Removing protection does not delete the title.

![Keep's Kept page in dark mode, with keeper names, protection countdowns, All Keeps and My Keeps filters, and controls to manage or remove a Keep.](screenshots/kept.png)

## Kept when empty — light mode

When there are no protected titles, **Kept** points you back to Leaving.

![The empty Kept page in light mode with the Keep icon and a reminder to find a favorite in Leaving.](screenshots/kept-empty-light.png)

## Manage Library — light mode

Review downloaded titles and their file sizes, search across your granted libraries, and choose what you no longer want. Deletion permanently removes media files and requires confirmation. Your permissions determine which titles and actions are available.

![Keep's Manage Library page in light mode, with library shortcuts, search, movie file sizes, and Delete buttons.](screenshots/manage-library.png)

### Show details

Open a show to see request history and a Leaving estimate when available. Expand **Seasons** to review availability by season. The actions at the bottom let authorized users manage downloaded seasons or delete the series.

![The Last of Us on Jellyfin with an estimated Leaving date, season list and library management actions.](screenshots/jellyfin-show.png)

## Manage seasons — dark mode

Choose downloaded seasons individually, compare their episode counts and file sizes, and review your selection before confirming deletion. The series and other seasons remain in place.

![Keep's Manage Seasons dialog in dark mode, listing downloaded seasons, episode counts, file sizes, selection switches, and a Review deletion button.](screenshots/manage-seasons.png)

## Confirm season deletion — dark mode

Review the selected season before permanently removing its files. Confirming deletion also turns off automatic downloads for that season. The series and other seasons remain. Confirm with **Delete 1 season**, or choose **Back to seasons** to change your selection.

![Keep's season-deletion confirmation in dark mode, reviewing Season 3 of American Horror Story, explaining permanent file removal, and offering Delete 1 season or Back to seasons.](screenshots/confirm-season-deletion.png)
