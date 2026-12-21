# Move the Windows multi-user library to Portainer + TrueNAS

For an authenticated Windows library (the `proxyforge.cmd` launcher), choose portable collection transfer (recommended for a fresh server) or an offline full-data copy. Keep a separate stopped-server backup either way.

## Layout

- Linux Docker host: `/opt/proxyforge/{input,output,data}`, including accounts,
  project JSON, preferences, private upload aliases and variant index. Retain legacy files only until verified and archived.
- TrueNAS: a dedicated writable NFS dataset with `images` and `work` subdirectories. Shared immutable blobs (including private uploads), PDF orders, previews, transient downloads and transfer files live on the NAS. Variant JSON and SQLite remain local.
- The container still sees `/app/output/shared-art/images`, so existing absolute
  Docker references do not need to be rewritten.

## 1. TrueNAS and Linux Docker host

Create a dedicated dataset (for example `/mnt/tank/proxyforge`) and an NFS share
restricted to the Docker host's IP address. Grant read/write access to a dedicated
service user/group; use Mapall User/Group for this share if needed so the
container's root UID is mapped to that non-root account. Do not export it to
everyone or enable unrestricted root access. Enable NFS at boot.

On the Linux Docker host, install NFS client utilities and rsync (on
Debian/Ubuntu: `sudo apt install nfs-common rsync`). Replace the example NAS
address and export path with your actual values:

```sh
sudo mkdir -p /mnt/proxyforge-nas
sudo mount -t nfs -o vers=4.1,hard 192.168.1.50:/mnt/tank/proxyforge /mnt/proxyforge-nas
findmnt --mountpoint /mnt/proxyforge-nas
```

Only after confirming it is mounted, create `/mnt/proxyforge-nas/images` and `/mnt/proxyforge-nas/work`.
Configure the mount to survive reboot (for example in `/etc/fstab` on a
systemd-based Linux host):

```fstab
192.168.1.50:/mnt/tank/proxyforge /mnt/proxyforge-nas nfs rw,vers=4.1,hard,_netdev,nofail,x-systemd.automount 0 0
```

Test mounting and write access before deploying. Leave the underlying local
mount point empty. The stack refuses to create missing host directories and
refuses to start without a writable NAS image directory and marker file.

## 2. Choose a migration method

### Recommended: portable collection export/import

On Windows update ProxyForge, sign in as each account, and use **Mis proyectos → Exportar todos mis proyectos**. The ZIP includes active projects, chosen art references, user style/preferences, local images, private reusable tokens and common backs. Downloadable pinned art is omitted by default; enable the full-image option for offline fidelity. No PDF, account passwords, sessions or other users' projects are included. Keep a separate backup of the full library for rollback.

For a fresh deployment create empty local input/output/data directories and initialize the NAS mounts:

```sh
sudo mkdir -p /opt/proxyforge/input /opt/proxyforge/output /opt/proxyforge/data
findmnt --mountpoint /mnt/proxyforge-nas
sudo mkdir -p /mnt/proxyforge-nas/images /mnt/proxyforge-nas/work
sudo touch /mnt/proxyforge-nas/images/.proxyforge-nas /mnt/proxyforge-nas/work/.proxyforge-nas
```

Deploy using step 3. Create the destination accounts with `python -m src.accounts add USERNAME` in the container (existing passwords can be kept by copying the stopped source SQLite database separately before starting, but do not copy it over an active or existing account database). Sign into each account and use **Importar colección ZIP**. Existing project IDs are skipped, not overwritten. The importer prioritizes matching exact art in the shared bank, then uses the existing providers; unavailable versions remain missing for review. Private reusable tokens are restored privately, while images applied to regular decks follow the existing shared-bank policy. The ZIP limit is 2 GiB (4 GiB expanded); reverse proxy body limits and timeouts must allow this upload. Continue with step 4.

### Alternative: copy the full library (including accounts and old PDFs)

Do not run the legacy account migration or recreate existing users after copying the full authenticated library.

In Windows PowerShell, from the ProxyForge repository, stop the application and
make an archive outside the repository:

```powershell
.\proxyforge.cmd Stop
$backup = Join-Path (Split-Path -Parent (Get-Location).Path) ("proxyforge-migration-" + (Get-Date -Format yyyyMMdd-HHmmss) + ".tar")
tar.exe -cf $backup input output data
if ($LASTEXITCODE -ne 0) { throw "Backup failed" }
Get-FileHash $backup -Algorithm SHA256
scp $backup usuario@IP_DOCKER:~/proxyforge-migration.tar
```

If any of the three directories does not exist, omit it from the archive and
create it at the destination. The archive contains password hashes, sessions and
private projects; transfer it securely and keep it outside public shares.

On the Docker host, verify the SHA-256 matches and extract into a **new empty**
local directory. Do not overwrite an existing deployment.

```sh
sha256sum ~/proxyforge-migration.tar
sudo mkdir -p /opt/proxyforge
sudo tar -xf ~/proxyforge-migration.tar -C /opt/proxyforge
sudo mkdir -p /opt/proxyforge/{input,output,data}
sudo test -f /opt/proxyforge/output/accounts.sqlite3
sudo test -f /opt/proxyforge/output/shared-art/variants.json
```

Check the mount again before copying the blobs. Use a new empty NAS images
directory for this migration; do not combine unrelated libraries.

```sh
findmnt --mountpoint /mnt/proxyforge-nas
sudo mkdir -p /mnt/proxyforge-nas/images
sudo rsync -rt /opt/proxyforge/output/shared-art/images/ /mnt/proxyforge-nas/images/
sudo rsync -rcni /opt/proxyforge/output/shared-art/images/ /mnt/proxyforge-nas/images/
```

The checksum dry-run should report no file changes. Do not proceed if there
were transfer errors. Create the startup marker only after verification:

```sh
sudo touch /mnt/proxyforge-nas/images/.proxyforge-nas
```

Prepare the NAS work folder and copy any existing PDF orders by account, while the app is stopped:

```sh
sudo mkdir -p /mnt/proxyforge-nas/work
sudo touch /mnt/proxyforge-nas/work/.proxyforge-nas
for account in /opt/proxyforge/output/users/*; do
  [ -d "$account/output/mtg" ] || continue
  destination="/mnt/proxyforge-nas/work/users/$(basename "$account")/mtg"
  sudo mkdir -p "$destination"
  sudo rsync -rt "$account/output/mtg/" "$destination/"
  sudo rsync -rcni "$account/output/mtg/" "$destination/"
done
```

Keep the original local copies until verified. New PDF orders, previews and transfer files now go to the NAS.

Keep the local image copy for rollback until the new deployment is verified.
The nested bind mount hides this copy inside the container.

## 3. Deploy in Portainer

Use a Docker Standalone Git stack:

- Repository: `https://github.com/yerayfenes/ProxyForge`
- Reference: `refs/heads/archidekt-soriano`
- Compose path: `docker-compose.truenas.yml`
- Environment: `PROXYFORGE_DATA_DIR=/opt/proxyforge`,
  `PROXYFORGE_NAS_IMAGES_DIR=/mnt/proxyforge-nas/images`,
  `PROXYFORGE_NAS_WORK_DIR=/mnt/proxyforge-nas/work`.

For least privilege on a fresh deployment, set `PROXYFORGE_UID` and
`PROXYFORGE_GID` to the numeric IDs of a dedicated non-root service account on
the Docker host. The Compose defaults remain `0:0` for compatibility with
existing installations. Before deploying with non-root IDs, grant the account
read/write access to the three local data directories, and configure the NFS
dataset's service identity/permissions (or dedicated Mapall mapping) so that
the same container process can read and write both NAS directories. Preserve
ownership of existing data until a stopped-server backup has been made; never
recursively chown an unrelated or shared NAS tree. Verify the startup write
probes and account login/import/PDF operations before switching an existing
installation to non-root.

Keep the default loopback binding and secure cookies when using a host HTTPS
reverse proxy. If the reverse proxy is another container, connect it to the
stack network and proxy to `web:8501`. See the normal Portainer deployment
instructions for HTTPS and request size/timeouts. Never expose the built-in
HTTP service to the public internet.

If the environment cannot build a Git stack, build and deploy from a checkout
on the Docker host using Docker Compose and the same environment variables.
Do not start a second server against the same data.

### Remote access through HTTP proxies

The web UI submits deck imports, portable ZIP imports and PDF generation as
owner-scoped asynchronous jobs. Once the request body has been received, the
server returns HTTP 202 and the browser polls progress and the final result.
Jobs survive a dropped browser connection while the process remains running;
they do not survive a container restart. Results are kept in process memory
for a limited time. Up to four background jobs/uploads are admitted at once;
mutations remain serialized across accounts. Keep one server replica and
avoid redeploying while an import or print job is active.

Portable recovery batches up to 64 entries at a time, checking the shared bank
and exact-art availability before downloading in parallel with
`PROXYFORGE_WORKERS`. It does not select a different artwork if a pinned
version is unavailable. Shared-bank and project metadata writes stay serial.

A reverse proxy can still impose request body limits or upload timeouts before
the asynchronous job is accepted. For example, a ZIP larger than the proxy's
request limit needs a separate private/direct HTTPS path or another supported
transfer mechanism; this change does not add chunked uploads. Keep the NAS
transfer directory mounted and writable. Large ZIP export/downloads may
also still be subject to proxy limits.

### Temporary print orders and shared printing

The web UI generates temporary print files under
`/app/output/nas-work/print-spool/<requesting-account>/<random-job-id>/`.
They are not part of the library or the persistent PDF cache. A file is
eligible for automatic removal 15 minutes after the origin completes a
successful transfer, or 24 hours after generation if not downloaded.
Use the UI's "Ya guardé los archivos" button after verifying all downloads
to delete the complete job immediately. Interrupted origin transfers remain
retryable, and active rendering/downloads are excluded from cleanup. Because
a proxy may finish receiving bytes before the client saves them, successful
origin transfer is not proof of client-side persistence. The server sweeps
the dedicated spool periodically, including after restarts.

Each account may grant print-only access to selected projects to another
existing account by username. The recipient can combine those projects
with their own, but cannot open or edit the owner's projects or download
the owner's print jobs. Permissions are stored in the account SQLite
database and can be revoked. Revocation prevents future generation but
cannot revoke a previously generated or downloaded copy.

Choose one PDF or a maximum number of A4 sheets per PDF. Each sheet
contains nine physical card slots and two consecutive PDF pages
(front/reverse). The order is split at whole-sheet boundaries, including
splitting large card quantities; only the last sheet may be partially
filled. Original image quality and duplex alignment are unchanged.
Multiple files have individual download links to avoid browser restrictions
on automatic bulk downloads.

Existing cached orders and older API clients are not automatically migrated
or deleted by the new temporary-spool feature. The new web UI explicitly
requests temporary jobs. Do not remove the old PDF directory until you
have checked whether any users still need those files. Backups must include
the account database with its print-sharing grants; the temporary spool
does not need backing up.

## 4. Verify before retiring Windows

In the running web container's Portainer console:

```sh
python -m src.accounts list
python -m src.verify_migration
```

The second command is read-only and reports account names, active and archived
project counts, bank variants, unresolved faces and broken references. Existing
unresolved faces are counted separately from paths pointing to absent files.
Compare with the old library; do not accept unexpected missing references.
Sign in with the existing password, check each user's projects and preferences,
private reverses, two-faced cards and sample PDF output. Test one new import and
confirm images appear in the NAS directory. Keep both backups and never run the
old server concurrently with the new one against shared storage.

For rollback stop the new stack before restarting the untouched Windows copy.
New changes made on the destination after the cutover are not automatically
copied back. After verification, the redundant local shared image directory can
be archived to reclaim disk space (leave an empty directory at the original
mount target if needed). Do not remove the rest of `output`.

Back up both the local data directory and the NAS image dataset with the app
stopped or using a coordinated snapshot. A Portainer configuration backup alone
is not an application-data backup. Restrict access to all backups.
