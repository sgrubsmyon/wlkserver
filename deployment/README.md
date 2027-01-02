# Deploying the API as a systemd service

The unit file `wlkserver.service` assumes:

- the checkout lives in `/opt/wlkserver`,
- a dedicated system user `wlkserver` runs it,
- the venv is `/opt/wlkserver/python/venv`,
- the API listens on port 8000.

Adjust those paths/user in the unit if your layout differs.

## 0. Prerequisites

The system packages and the MariaDB database must exist first; the main
`README.md` describes them in detail. In short, on a fresh Ubuntu:

```
sudo apt update
sudo apt install -y mariadb-server python3-venv python3-dev build-essential pkg-config libmariadb-dev rsync nginx
sudo systemctl enable --now mariadb
sudo mariadb-secure-installation # <-- TODO
```

`build-essential`, `pkg-config` and `libmariadb-dev` are required because the
Python MariaDB connector is built from source. The web client runs on
[Bun](https://bun.com/docs/installation):

```
curl -fsSL https://bun.com/install | bash
```

Create the database users, then the database itself (from the repository
root; this **drops** an existing `kasse` and `kasse_training`):

```
sudo mariadb
```
```sql
CREATE USER 'kassenadmin'@'localhost' IDENTIFIED BY 'your-admin-password';
CREATE USER 'mitarbeiter'@'localhost' IDENTIFIED BY 'your-cashier-password';
```
```
sudo mariadb < deployment/create_db.sql
```

Set the same `kassenadmin` password in `/opt/wlkserver/python/.env` (step 4).

## 1. Create the service user

The API only needs read access to the code and `.env` plus access to the
database (and the TSE serial device, if used). It has no reason to log in:

```
sudo useradd --system --home /opt/wlkserver --shell /usr/sbin/nologin wlkserver
```

For the TSE, add it to the group that owns the device (usually `dialout`) and
uncomment `SupplementaryGroups=dialout` in the unit:

```
sudo usermod -aG dialout wlkserver
ls -l /dev/ttyACM0   # check owner/group
```

## 2. Copy the code

From the repository root:

```
sudo mkdir -p /opt/wlkserver
sudo rsync -a --delete --exclude python/venv --exclude python/.env --exclude .git \
    ./ /opt/wlkserver/
sudo chown -R wlkserver:wlkserver /opt/wlkserver
```

`python/tse_commissioning.jsonl`, if present, is runtime data — keep it out of
the copy or leave it in place on updates.

## 3. Install the Python environment (as the service user)

```
sudo -u wlkserver python3 -m venv /opt/wlkserver/python/venv
sudo -u wlkserver /opt/wlkserver/python/venv/bin/pip install -r /opt/wlkserver/python/requirements.txt
```

No C toolchain beyond step 0 is needed for the TSE: the SE-API libraries are
vendored prebuilt in `assets/SE-API-C/bin/` (see `python/README.md`).

## 4. Configure

Create `/opt/wlkserver/python/.env` (git-ignored, never commit it):

```
sudo -u wlkserver touch /opt/wlkserver/python/.env
sudo chmod 600 /opt/wlkserver/python/.env         # Only wlkserver user can read, file will contain credentials
sudo -u wlkserver vim /opt/wlkserver/python/.env
```

The .env must contain at least:

```
DBHOST=localhost
DBNAME=kasse
DBUSER=kassenadmin
DBPASS=your-admin-password
AUTH_SECRET=…          # long random value, not the dev placeholder
```

Generate `AUTH_SECRET` with
`python3 -c "import secrets; print(secrets.token_hex(32))"`.
Add the TSE and DSFinV-K variables from the table in `python/README.md` when
they apply. The ODS exports need the Java POS templates: copy
`../git/vorlagen/` to `/opt/wlkserver/vorlagen/`:

```
sudo -u wlkserver cp -ir ../git/vorlagen/ /opt/wlkserver/vorlagen/
```

and set `VORLAGEN_DIR=/opt/wlkserver/vorlagen` (the default `../git/vorlagen` only
matches a development checkout). A missing template makes that one export fail
with a 500 and a `VORLAGEN_DIR` hint; everything else keeps working. The file is
read by `config.py` itself, so no `EnvironmentFile` is needed in the unit. Make
it readable for the service user only:

For a fresh install the schema is created by `deployment/create_db.sql` (step
0). When upgrading an existing database instead, run the migrations in
`migrations/` (see `migrations/migrate_current_db.sh`) as `kassenadmin` before
the first start.

## 5. Install and start the service

```
sudo cp deployment/wlkserver.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wlkserver
systemctl status wlkserver
journalctl -u wlkserver -f
```

Check the service is up on the server itself:
`curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/tse/status`
(401 without a token means it is running). The API listens on localhost only;
step 6 publishes it, and the interactive docs are then at
`https://<host>/api/docs`. Do not open port 8000 in the firewall.

Then change the bootstrap admin password (`admin` / `changeme`) as described in
the main `README.md`:

```
curl -X POST http://127.0.0.1:8000/auth/login \
    -H 'Content-Type: application/json' \
    -d '{"username": "admin", "password": "changeme"}'
curl -X POST "http://127.0.0.1:8000/users/1/reset-password?new_password=your-new-password" \
    -H "Authorization: Bearer <access_token>"
```

## 6. Same-origin deployment behind nginx

From the repository root. The SvelteKit client runs as a standalone **Bun**
server (`@sveltejs/adapter-bun`) on `127.0.0.1:3000`; nginx terminates TLS and
forwards everything to it, so the browser only ever talks to one origin.
`deployment/nginx-wlkserver.conf`, `deployment/wlkclient.service` and
`deployment/make_tls_cert.sh` implement this; the backend already runs with
`--root-path /api` (step 5).

1. Internal CA and certificate (replace hostname/IP with the server's):

   ```
   sudo deployment/make_tls_cert.sh wlk.example.lan 192.168.1.50
   ```

   The CA key `/etc/ssl/wlkserver/ca.key` is the trust anchor - back it up and
   keep it offline. Install `/etc/ssl/wlkserver/ca.pem` on every POS PC,
   tablet and script host. Renewal: rerun the script, then
   `sudo systemctl reload nginx`.

   Only `ca.key` is secret; `ca.pem` can be copied freely. Import it once per
   device - not per renewal, since the script keeps the CA and only re-issues
   the server certificate. Download it on the device (plain HTTP, works before
   the CA is trusted):

   ```
   curl -O http://wlk.example.lan/wlkserver-ca.crt
   ```

   Plain HTTP is only used for this path, and only for the LAN - open port 80
   from the shop network, otherwise step 5 and 6.5 leave it closed and the
   download fails while HTTPS already works:

   ```
   sudo ufw allow from 192.168.0.0/16 to any port 80 proto tcp
   ```

   Then verify the fingerprint: `openssl x509 -in wlkserver-ca.crt -noout -fingerprint -sha256`.

   A `403 Forbidden` here means nginx cannot read the file: workers run as
   `www-data`, and `/etc/ssl/wlkserver` created by an older version of the script
   was `700 root`. Earlier script versions caused this; the current one writes
   `755`. Fix an existing install without touching the keys:

   ```
   sudo chmod 755 /etc/ssl/wlkserver
   sudo chmod 644 /etc/ssl/wlkserver/ca.pem
   sudo systemctl reload nginx
   curl -sI http://wlk.example.lan/wlkserver-ca.crt | head -1    # 200
   ```

   Linux (Debian/Ubuntu):

   ```
   sudo cp wlkserver-ca.crt /usr/local/share/ca-certificates/
   sudo update-ca-certificates
   curl -sI https://wlk.example.lan/ | head -1   # no certificate warning
   ```

   Fedora/openSUSE: copy to `/etc/pki/ca-trust/source/anchors/` and run
   `sudo update-ca-trust`. Chromium/Chrome use the system store, Firefox has
   its own: Settings → Privacy & Security → Certificates → View Certificates →
   Authorities → Import, and tick "Trust this CA to identify websites". After
   the import scripts can use the system bundle, except for programs with their
   own store (`curl --cacert wlkserver-ca.crt`,
   `NODE_EXTRA_CA_CERTS=…/wlkserver-ca.crt` for Bun/Node).

   Android: transfer the file (the `.crt` suffix makes tapping open the
   installer), then Settings → Security → Encryption & credentials → Install a
   certificate → CA certificate. Android 11+ hides that path; use the Settings
   search for "CA certificate". Chrome and Fully Kiosk/WebView accept
   user-installed CAs.

   iOS/iPadOS: open the file to install the profile, then Settings → General →
   About → Certificate Trust Settings and enable full trust for the CA -
   without that second step Safari still rejects the certificate.

   A device needs the CA reinstalled only if `ca.key` is lost and a new CA is
   generated, which is why the key must be backed up offline.

2. Client build. The app has server-side loads (login guard, TSE status) and
   the `/api` proxy route that turns the httpOnly login cookie into the bearer
   token, so it must run as a server - a static build is not enough:

   ```
   cd ../wlkclient/svelte-kit
   bun install
   bun run build          # bun --bun vite build, output in ./build
   ```

3. Client service:

   ```
   sudo cp deployment/wlkclient.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now wlkclient
   ```

   The unit sets `HOST=127.0.0.1`, `PORT=3000`, `ORIGIN=https://wlk.example.lan`
   and `API_URL=http://127.0.0.1:8000`; adjust the paths and the service user.

4. Site config:

   ```
   sudo cp deployment/nginx-wlkserver.conf /etc/nginx/sites-available/wlkserver
   sudo sed -i 's/wlk\.example\.lan/your-server-name/g' /etc/nginx/sites-available/wlkserver
   sudo ln -sf /etc/nginx/sites-available/wlkserver /etc/nginx/sites-enabled/wlkserver
   sudo rm -f /etc/nginx/sites-enabled/default
   sudo nginx -t && sudo systemctl reload nginx
   ```

5. Firewall: only HTTPS (and the LAN-only SSH) should be reachable.

   ```
   sudo ufw allow 443/tcp
   sudo ufw delete allow 8000/tcp   # if an earlier step opened it
   ```

Result: `https://wlk.example.lan/` is the client, `https://wlk.example.lan/api/`
the API. Because both share an origin, CORS is not involved in production; the
`CORS_ORIGINS` allowlist remains only for the Vite dev server on port 5173. The
`/api/` requests go through the Bun server (not straight to uvicorn), which adds
the bearer token from the login cookie - routing them directly to port 8000
would answer 401.

The same config exposes `https://wlk.example.lan/aktuelle-quittung` for the
phone at the counter. It has no login but is restricted to the private address
ranges in the nginx `location ^~ /aktuelle-quittung` block. If your shop LAN
uses a different range, adjust the `allow` lines before deploying. The page
shows the latest receipt only after its PDF upload succeeded; it polls the
status every 3 seconds. Phone/kiosk setup, wake lock, print fallback and
retention are described in `../docs/AKTUELLE_QUITTUNG.md`.

## Client name resolution (`wlk.example.lan`)

Everything above assumes the POS devices can resolve the server's LAN name. A
single hostname does not justify Pi-hole; `dnsmasq` is one package and one
config line:

```
sudo apt install dnsmasq
sudo tee /etc/dnsmasq.d/wlk.conf <<'EOF'
address=/wlk.example.lan/192.168.1.50
EOF
sudo systemctl restart dnsmasq
```

Replace name and IP with the values used for the certificate in step 6. If
`systemd-resolved` runs (Debian/Ubuntu: it listens on `127.0.0.53:53`), it already
holds port 53 and dnsmasq fails with `failed to create listening socket for port
53: Address already in use`. Disable only its stub listener - resolved keeps
working as a client - and stop `/etc/resolv.conf` from pointing at the dead stub:

```
sudo sed -i 's/^#\?DNSStubListener=.*/DNSStubListener=no/' /etc/systemd/resolved.conf
sudo systemctl restart systemd-resolved
sudo ln -sf /run/systemd/resolve/resolv.conf /etc/resolv.conf
```

That file holds the real upstream servers. Give dnsmasq the same upstream
explicitly (router IP); otherwise it reads `/etc/resolv.conf` and can end up
asking itself:

```
echo 'server=192.168.1.1' | sudo tee -a /etc/dnsmasq.d/wlk.conf
sudo systemctl restart dnsmasq
dig +short wlk.example.lan @127.0.0.1    # must print the IP
```

`sudo ss -lptn 'sport = :53'` now shows dnsmasq instead of `systemd-resolve`.

Devices only use it if the router hands it out, so set the server as DNS server
in the router's DHCP settings - both IPv4 and IPv6 (DNSv6/RDNSS). Keep the
router as the secondary DNS server so internet access survives a server
outage; only the local name is unavailable then. Allow DNS in the firewall:

```
sudo ufw allow from 192.168.1.0/24 to any port 53
```

Without DNS the deployment still works via IP, because `make_tls_cert.sh` puts
the IP into the certificate's SAN - but `ORIGIN` in `wlkclient.service` and
`server_name` in the nginx site then have to use that IP as well. A `.lan` name
(customer installs use `wlk.wlbonn.lan`) is fine: the TLD is not delegated, so
it cannot fall to a real registry, and while dnsmasq answers it no query leaves
the LAN. `.home.arpa` (RFC 8375) or `.internal` are only naming conventions -
there is no reason to re-issue certificates and services just to switch.

## 7. Backups

`deployment/backup_db.sh` dumps the database from the credentials in
`python/.env` (no second place for the password), gzips it into
`/var/backups/wlkserver` and deletes dumps older than `KEEP_DAYS` (default 30).
It is driven by a systemd timer:

```
sudo cp deployment/wlkserver-backup.service deployment/wlkserver-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wlkserver-backup.timer
sudo deployment/backup_db.sh          # once now, to verify
```

The target directory and retention are controlled by `BACKUP_DIR` and
`KEEP_DAYS` in the service unit. Prefer a drop-in so a later copy of the unit
does not overwrite them:

```
sudo systemctl edit wlkserver-backup.service
```

```ini
[Service]
Environment=BACKUP_DIR=/srv/backups/wlkserver
Environment=KEEP_DAYS=60
```

Use an absolute path; systemd does not expand `~` or `$VARS`. If the directory
is on a separate mount, also add `RequiresMountsFor=/srv/backups` under
`[Unit]` so the backup does not run before the filesystem is mounted. Then
reload and test:

```
sudo systemctl daemon-reload
sudo systemctl start wlkserver-backup.service
journalctl -u wlkserver-backup.service -n 20
```

Restore into a fresh database:

```
zcat /var/backups/wlkserver/kasse_<timestamp>.sql.gz | sudo mariadb kasse
```

Replace the directory with your `BACKUP_DIR` if you changed it.

The dump does not contain `python/.env` or `python/tse_commissioning.jsonl`.
Both are irreplaceable (AUTH_SECRET, TimeAdmin PIN, TSE progress) and must be
backed up separately with restrictive permissions - the TSE PUKs exist only on
paper.

## 8. Training instance (sandbox)

`deployment/wlkserver-training.service` runs a second API instance against a
separate database. It sets `TRAINING_MODE=1` in the unit itself; do **not** put
`TRAINING_MODE` into `python/.env`, because the production unit reads that file
too. The sandbox URL belongs in `.env` (it is ignored while training mode is
off):

```
TRAINING_DB_URL=mariadb+mariadbconnector://kassenadmin:your-admin-password@localhost/kasse_training
```

`deployment/create_db.sql` already creates `kasse_training` and its grant. The
instance creates the schema and seeds the test catalog on first start, mirrors
the production users, and never wipes data on restart (`POST /training/reset`
is the only reset). It signs receipts on the real TSE and needs the same
`SupplementaryGroups=dialout` as the production unit.

```
sudo cp deployment/wlkserver-training.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wlkserver-training
journalctl -u wlkserver-training -f
```

The instance listens on `127.0.0.1:8001` only. Publish it through nginx (a
separate `server` block or a `location` with a matching `--root-path`) if POS
clients should reach it over the network.



## Updating

From the repository root:

```
cd ~/wlkserver
git pull
sudo systemctl stop wlkserver
sudo rsync -a --delete --exclude python/venv --exclude python/.env --exclude .git \
    --exclude bilder --exclude abrechnungen --exclude exporte \
    ./ /opt/wlkserver/
sudo chown -R wlkserver:wlkserver /opt/wlkserver
sudo -u wlkserver /opt/wlkserver/python/venv/bin/pip install -r /opt/wlkserver/python/requirements.txt
sudo systemctl start wlkserver
```

`python/.env` is excluded so the server configuration and secrets are not
overwritten by the development checkout.

Keep the service at **one worker** (the unit sets `--workers 1`): the TSE
client serializes SE-API calls with a per-process lock.
