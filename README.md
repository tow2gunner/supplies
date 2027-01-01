# Supplies

A self-hosted inventory tracker for food, household supplies and equipment. Use a keyboard-style barcode scanner or search the catalog. Track sites, areas, racks, shelves, floors, individual containers and stock lots. Export label data to CSV or Excel for use in your printing software.

## Clean installation

Use Linux with Docker Engine, Docker Compose v2 supporting --wait, and OpenSSL 1.1.1 or later. Use a fresh, private directory, outside any existing deployment. Run all installation commands as the same Docker-capable user.

```sh
git clone https://github.com/tow2gunner/supplies.git
cd supplies
sh install.sh
```

If you downloaded a ZIP, extract it and run the last command in the directory containing compose.yaml. The default listener is https://localhost:8444 on the Docker host. To bind to a particular LAN address, specify it on the **first** run instead, substituting your host address.

```sh
BIND_IP=192.0.2.10 HTTPS_PORT=8444 sh install.sh
```

The installer saves these values in .env. For a later change, edit .env and rerun the installer. Only the HTTPS proxy publishes a port.

### HTTPS prompt

1. Supply paths to a PEM certificate chain and its matching unencrypted PEM key. The installer copies them into private/.
2. Or enter an FQDN such as supplies.example.com. The installer generates a self-signed certificate valid for 365 days for that hostname, localhost and 127.0.0.1. Clients must trust the certificate to avoid warnings. Configure DNS separately so the hostname resolves to the Docker host.

Reinstallation keeps the existing certificate. To renew, replace private/server.crt and private/server.key together and rerun the installer. Use a trusted certificate for public access.

### First login

```sh
cat secrets/def_creds.txt
```

The installer generates a unique password. You can instead supply a private secrets/def_creds.txt before the first run, using these two lines with your own values.

```text
Username: your-admin-name
Password: replace-with-your-own-random-password
```

Usernames permit 1–64 letters, digits, dots, hyphens or underscores. Passwords require 12–128 characters. Use a password manager. Change the first password in **Administration → Users**, then remove the bootstrap file. The database holds password hashes. Editing the bootstrap file does not reset accounts. There is no shared default password.

**Administrators** can add accounts, remove other accounts, and reset passwords. **Inventory users** can change their own passwords. Both roles share full inventory, report, site and catalog access. Role separation applies to account management.

Sign out on shared devices. Sessions also end after 12 hours without activity, or after 7 days. Changing a password signs out that user's other devices. Five wrong passwords or codes block further attempts for 15 minutes.

### Two-step sign-in

Each user can add a second step using any authenticator app (TOTP). Open **Administration → Users → Two-step sign-in** (**My password** for inventory users), then scan the QR code or type the setup key into the app. Save the ten recovery codes. Each one works once if the authenticator is lost.

Administrators can require two-step sign-in for everyone, and can reset it for another user. If the only administrator is locked out, run one of these on the Docker host:

```sh
docker compose exec app python accounts.py unlock USERNAME       # clear failed attempts
docker compose exec app python accounts.py reset-totp USERNAME   # also turn off two-step sign-in
```

Codes depend on the time, so keep the Docker host's clock accurate.

Authenticator secrets are encrypted with TOTP_KEY from .env, which is not part of database backups. Keep a copy of .env somewhere safe, separate from the backups. Without the original key, authenticator codes stop working, but recovery codes and reset-totp still do.

### First inventory

1. Add a site, then an area in Administration. Add optional storage levels.
2. Scan a product or find it by name. Unknown UPC lookups send the barcode to Open Food Facts. Check package details before saving.
3. Receive stock at a location. Sealed case quantities convert to individual units. For a movable physical case, create a separate container and place stock inside.
4. Choose Export label data to select products and copy counts. Both CSV and XLSX use Description, BarcodeText, Barcode and Unit. Each selected copy produces one row.

## Maintenance

Run sh install.sh again after upgrading the source files. Back up before updating. Do not replace the deployment directory with a fresh checkout. Keep .env, private/, secrets/, database/ and backups/ private. Never commit generated files or upload the contents of a running installation.

```sh
docker compose ps
docker compose logs --tail 50 app https
docker compose exec -T db pg_dump -U postgres -Fc > backups/manual.dump
```

The backup service writes daily PostgreSQL dumps under backups/ and prunes dumps older than 30 days. Copy important backups off the host. Dumps contain accounts (hashed passwords and encrypted authenticator secrets), inventory, images and history. Keep the credentials and certificates separately. Restore into a separate empty deployment first and verify before switching over.

This project uses Flask, Gunicorn, PostgreSQL, nginx and Docker Compose. Product data from [Open Food Facts](https://world.openfoodfacts.org/) is subject to its database and image licenses.

