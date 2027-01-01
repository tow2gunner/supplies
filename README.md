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
2. Or enter an FQDN such as supplies.example.com. The installer generates a self-signed certificate valid for 365 days for that hostname, localhost and 127.0.0.1. Clients must trust the certificate to avoid warnings.
3. Or get a free, publicly trusted [Let's Encrypt](https://letsencrypt.org/) certificate that renews automatically. See the requirements below.

For options 1 and 2, configure DNS separately so the hostname resolves to the Docker host. Reinstallation keeps the existing certificate. To renew, replace private/server.crt and private/server.key together and rerun the installer.

To change the certificate setup later, run `sh install.sh --https`.

### Let's Encrypt

Before choosing option 3 you need:

- a hostname with a public DNS record pointing to your public IP address
- TCP port 80 on that address reaching this host, both now and for every renewal. Behind a router, forward port 80.
- Docker Compose 2.24.4 or later

This does not work for localhost, for private-only names, or where the internet provider blocks port 80 or shares one address between customers. Use option 1 or 2 there.

Port 80 only answers Let's Encrypt. The application stays on the HTTPS port, which does not need to be open to the internet. The hostname appears in public certificate logs.

**Test first.** This requests a throwaway certificate from the Let's Encrypt staging service, which does not count against production limits. It works before or after installation and changes nothing:

```sh
sh test-letsencrypt.sh supplies.example.com
```

The installer runs the same test and only requests the real certificate if it passes. If the test fails, it prints the reason and keeps the current setup.

If port 80 on this host is taken, use another port and forward public port 80 to it. Use the same value for the test and the installer, which saves it in .env:

```sh
HTTP_PORT=8080 sh test-letsencrypt.sh supplies.example.com
HTTP_PORT=8080 sh install.sh --https
```

To repeat the test on an installation that already uses Let's Encrypt, free the port first. The application is unavailable meanwhile:

```sh
docker compose stop https
sh test-letsencrypt.sh
docker compose start https
```

nginx renews the certificate itself, without a restart. Renewal problems appear in `docker compose logs https`. The account key and certificate are kept in the acme Docker volume, which `docker compose down -v` deletes.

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

**Administrators** can add accounts, remove other accounts, and reset passwords. **Inventory users** can change their own passwords. Both roles share full inventory, report, site and catalog access. Role separation applies to account management. HTTP Basic authentication is cached by the browser. Use a private window on shared devices and close it when finished.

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

The backup service writes daily PostgreSQL dumps under backups/ and prunes dumps older than 30 days. Copy important backups off the host. Dumps contain accounts, inventory, images and history. Keep the credentials and certificates separately. Restore into a separate empty deployment first and verify before switching over.

This project uses Flask, Gunicorn, PostgreSQL, nginx and Docker Compose. Product data from [Open Food Facts](https://world.openfoodfacts.org/) is subject to its database and image licenses.

