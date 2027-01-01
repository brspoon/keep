# Set up Keep

[**Plex**](#plex) · [**Jellyfin**](#jellyfin) · [Installation guide](INSTALLATION.md#finish-setup-in-your-browser) · [Viewer gallery](PREVIEW.md) · [Admin gallery](ADMIN_PREVIEW.md)

Choose the media server your Maintainerr instance uses. Each Keep installation connects to one server. Switching between Plex and Jellyfin requires a fresh installation.

These examples use fictional accounts, addresses and approval codes. Enter the ten-minute setup code printed by your installer.

## Plex

### 1. Start with the server owner

Choose **Plex**, enter your setup code and select **Continue with Plex**.

![Set up Keep with Plex selected and a field for the installer code.](screenshots/plex-setup.png)

### 2. Choose the Keep address

Both setup paths use this step. Select **Local network** to start at home, or test a **Public address** if your HTTPS domain already points to Keep. This is the address viewers will open.

![Keep address with a suggested local network URL and an option to use a public address.](screenshots/keep-address.png)

### 3. Verify your Plex server

Authorize Keep on Plex with the account that owns the server. Back in Keep, choose the server connected to Maintainerr. If you own several servers, check the name before continuing.

![Plex server selection with Home Cinema selected and Media Room available.](screenshots/plex-server.png)

### 4. Connect Maintainerr

Check the available libraries. Enter the Maintainerr address Keep can reach, including the port and any base path, then select **Find collections**.

![Verified Plex server with four libraries and a field for the Maintainerr address.](screenshots/plex-maintainerr.png)

### 5. Select collections

Select the collections you want in Leaving and choose **Verify and finish setup**.

![Plex setup with Movies leaving soon and TV shows leaving soon selected.](screenshots/plex-collections.png)

### 6. Open Keep

Check the owner, server and selected collections, then choose **Open Keep**.

![Setup verified with Plex and Maintainerr connected and two selected collections.](screenshots/plex-verified.png)

## Jellyfin

### 1. Enter your Jellyfin address

Choose **Jellyfin**. Enter the URL Keep uses to reach Jellyfin, including any base path, and the installer’s setup code. Continue to [choose the Keep address](#2-choose-the-keep-address).

![Set up Keep with Jellyfin selected, a server address and a setup code field.](screenshots/jellyfin-setup.png)

### 2. Verify an administrator

In Jellyfin, open your administrator profile and enter the code under **Quick Connect**. This code comes from Keep’s sign-in screen and is separate from the installer code. You can also choose **Password**. The administrator who finishes setup becomes the Keep owner.

![Keep waiting for the Jellyfin administrator to approve a sample Quick Connect code.](screenshots/jellyfin-owner.png)

### 3. Connect Maintainerr

Check the administrator and libraries, then enter the address of the Maintainerr instance paired with this Jellyfin server.

![Verified Jellyfin administrator, four available libraries and the Maintainerr address.](screenshots/jellyfin-maintainerr.png)

### 4. Select collections

Choose at least one collection and select **Verify and finish setup**. The owner can change the selection later under **Admin → Connections**.

![Jellyfin setup with two of four Maintainerr collections selected.](screenshots/jellyfin-collections.png)

### 5. Open Keep

Confirm the server and collections, then choose **Open Keep**. Other viewers can [sign in with their own accounts](PREVIEW.md#sign-in).

![Setup verified with Jellyfin and Maintainerr connected and two selected collections.](screenshots/jellyfin-verified.png)
