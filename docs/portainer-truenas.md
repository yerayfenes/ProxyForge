# Move the Windows multi-user library to Portainer + TrueNAS

Use this procedure for an already migrated, authenticated Windows library (the
`proxyforge.cmd` launcher). Keep the original application stopped while copying.
Do not run `src.accounts migrate` or create the same users again: the full SQLite
database and private libraries are already included.

## Layout

- Linux Docker host: `/opt/proxyforge/{input,output,data}`, including accounts,
  project JSON, preferences, private upload aliases, variant index, previews,
  existing PDFs and legacy files.
- TrueNAS: a dedicated writable NFS dataset with an `images` subdirectory.
  Only the shared immutable blobs (including private uploads) live on the NAS.
  The variant JSON and SQLite database stay on local storage.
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

Only after confirming it is mounted, create `/mnt/proxyforge-nas/images`.
Configure the mount to survive reboot (for example in `/etc/fstab` on a
systemd-based Linux host):

```fstab
192.168.1.50:/mnt/tank/proxyforge /mnt/proxyforge-nas nfs rw,vers=4.1,hard,_netdev,nofail,x-systemd.automount 0 0
```

Test mounting and write access before deploying. Leave the underlying local
mount point empty. The stack refuses to create missing host directories and
refuses to start without a writable NAS image directory and marker file.

## 2. Copy the full library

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

Keep the local image copy for rollback until the new deployment is verified.
The nested bind mount hides this copy inside the container.

## 3. Deploy in Portainer

Use a Docker Standalone Git stack:

- Repository: `https://github.com/yerayfenes/ProxyForge`
- Reference: `refs/heads/archidekt-soriano`
- Compose path: `docker-compose.truenas.yml`
- Environment: `PROXYFORGE_DATA_DIR=/opt/proxyforge`,
  `PROXYFORGE_NAS_IMAGES_DIR=/mnt/proxyforge-nas/images`.

Keep the default loopback binding and secure cookies when using a host HTTPS
reverse proxy. If the reverse proxy is another container, connect it to the
stack network and proxy to `web:8501`. See the normal Portainer deployment
instructions for HTTPS and request size/timeouts. Never expose the built-in
HTTP service to the public internet.

If the environment cannot build a Git stack, build and deploy from a checkout
on the Docker host using Docker Compose and the same environment variables.
Do not start a second server against the same data.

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
