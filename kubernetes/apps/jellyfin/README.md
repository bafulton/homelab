# Jellyfin

Self-hosted media server with Intel QuickSync hardware transcoding. 100% free and open source.

## Access

| Method | URL | Use Case |
|--------|-----|----------|
| LAN | `http://media.local` | Local access on home network |
| Private (Tailscale) | `https://jellyfin.catfish-mountain.com` | Remote access via Tailscale |

**Clients:**
- **Web UI**: Built-in, works in any browser
- **Apple devices**: Infuse (paid, polished UI) or native Jellyfin apps (free)
- **Other platforms**: Native Jellyfin apps (Android, Roku, Fire TV, etc.)

## Storage

| PVC | Size | Backed by | Backup |
|-----|------|-----------|--------|
| `jellyfin-config` | 5Gi | Longhorn (`config`) | Daily snapshots via Longhorn (5 retained) |
| `jellyfin-media` | 2Ti | Static hostPath on beelink (`/var/mnt/usb/jellyfin-media`) | Weekly restic backup to Garage via VolSync (3 weekly, 1 monthly) |

`jellyfin-media` is managed by the `local-storage` chart rather than Longhorn — Longhorn's engine timeout is incompatible with TB-scale volumes on slow USB drives. VolSync reads the live PVC directly (no snapshot step) and backs up via restic deduplication.

## Hardware Transcoding

Uses Intel QuickSync via the iGPU on nodes with Intel GPUs. Requires:
- **Talos extension**: `siderolabs/i915` (GPU firmware)
- **Infrastructure**: `intel-device-plugins` deployed first

The pod requests `gpu.intel.com/i915: 1` to access the GPU.

### Enable in Jellyfin UI

1. Go to Dashboard > Playback > Transcoding
2. Set Hardware acceleration to **Intel QuickSync (QSV)**
3. Enable hardware decoding for: H264, HEVC, VP9, AV1
4. Enable "Allow encoding in HEVC format"

## Media Organization

Jellyfin expects specific folder structures:

### Movies
```
/media/Movies/
├── Inception (2010)/
│   └── Inception (2010).mkv
└── The Matrix (1999)/
    └── The Matrix (1999).mkv
```

### TV Shows
```
/media/TV Shows/
└── Breaking Bad (2008)/
    ├── Season 01/
    │   ├── Breaking Bad S01E01.mkv
    │   └── Breaking Bad S01E02.mkv
    └── Season 02/
        └── Breaking Bad S02E01.mkv
```

## Restoring Media from External USB Drive

The media library lives at `/var/mnt/usb/jellyfin-media` on `beelink`. To restore from an external drive (e.g. after a wipe), use a privileged pod. These steps assume the source drive is exFAT-formatted with media in `Ben's Data/Movies` and `Ben's Data/TV Shows`.

### 1. Identify the source device

Plug in the drive, then list disks on beelink:

```bash
talosctl get disks -n 192.168.1.86
```

Look for the newly appeared USB device (e.g. `sdj`). Confirm its partition:

```bash
talosctl read /proc/partitions -n 192.168.1.86 | grep sdj
# e.g. sdj1
```

Cross-check which device is already mounted (so you don't confuse source/dest):

```bash
talosctl read /proc/mounts -n 192.168.1.86 | grep '/dev/sd'
# /dev/sda1 /var/mnt/usb xfs ... ← that's the jellyfin-media drive; source is the other one
```

Confirm the filesystem type from inside a privileged pod (see step 2):

```bash
kubectl exec -n garage media-import -- blkid /dev/sdj1
# Should show TYPE="exfat"
```

### 2. Create the import pod

The pod runs in the `garage` namespace (already labeled `privileged`), pinned to beelink, with three hostPath volumes: the host `/dev` tree (for raw device access), the host kernel modules (for `modprobe`), and the destination directory.

```bash
kubectl apply -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: media-import
  namespace: garage
spec:
  restartPolicy: Never
  nodeSelector:
    kubernetes.io/hostname: beelink
  containers:
    - name: import
      image: alpine:latest
      command: ["sh", "-c", "apk add --no-cache rsync && sleep infinity"]
      securityContext:
        privileged: true
      volumeMounts:
        - name: host-dev
          mountPath: /dev
        - name: host-modules
          mountPath: /lib/modules
        - name: destination
          mountPath: /mnt/dst
  volumes:
    - name: host-dev
      hostPath:
        path: /dev
    - name: host-modules
      hostPath:
        path: /lib/modules
    - name: destination
      hostPath:
        path: /var/mnt/usb/jellyfin-media
EOF

kubectl wait --for=condition=Ready pod/media-import -n garage --timeout=120s
```

> **Why `garage` namespace?** The `jellyfin` namespace doesn't have the `privileged` pod-security label, so direct `hostPath` volumes in pod specs are blocked there. The `garage` namespace is already labeled privileged (its permissions-fix Job needs a direct hostPath).

### 3. Mount the exFAT drive

The Talos kernel on beelink does **not** have the native exFAT module, but does have FUSE. Use `fuse-exfat`:

```bash
kubectl exec -n garage media-import -- sh -c "
  modprobe fuse
  apk add --no-cache fuse fuse-exfat
  mkdir -p /mnt/src
  mount.exfat-fuse /dev/sdj1 /mnt/src
  ls /mnt/src
"
```

### 4. Run rsync in the background

Both copy operations run sequentially, logged to `/tmp/rsync.log` inside the pod:

```bash
kubectl exec -n garage media-import -- sh -c "
  mkdir -p /mnt/dst/Movies '/mnt/dst/TV Shows'
  nohup sh -c '
    echo \"[\$(date)] Starting Movies copy\" >> /tmp/rsync.log
    rsync -a --info=progress2 \"/mnt/src/Ben'\''s Data/Movies/\" /mnt/dst/Movies/ >> /tmp/rsync.log 2>&1
    echo \"[\$(date)] Movies done\" >> /tmp/rsync.log
    echo \"[\$(date)] Starting TV Shows copy\" >> /tmp/rsync.log
    rsync -a --info=progress2 \"/mnt/src/Ben'\''s Data/TV Shows/\" \"/mnt/dst/TV Shows/\" >> /tmp/rsync.log 2>&1
    echo \"[\$(date)] TV Shows done\" >> /tmp/rsync.log
    echo \"[\$(date)] ALL DONE\" >> /tmp/rsync.log
  ' > /dev/null 2>&1 &
  echo PID:\$!
"
```

### 5. Monitor progress

```bash
# Check if rsync is still running
kubectl exec -n garage media-import -- ps aux | grep rsync

# Tail the log (note: --info=progress2 output is noisy with carriage returns)
kubectl exec -n garage media-import -- tail -20 /tmp/rsync.log

# Check destination file count / size
kubectl exec -n garage media-import -- du -sh /mnt/dst/Movies '/mnt/dst/TV Shows'
```

### 6. Unmount and clean up

**Important:** unmount the source drive before deleting the pod. Killing a pod with an active FUSE mount leaves the device dirty.

```bash
kubectl exec -n garage media-import -- umount /mnt/src
kubectl delete pod media-import -n garage
```

Once the pod is deleted, safely eject/unplug the external drive.

## Initial Setup

1. Wait for ArgoCD to sync (intel-device-plugins must be ready first)
2. Access `https://jellyfin.catfish-mountain.com` (requires Tailscale connection)
3. Run the setup wizard, create admin account
4. Add media libraries pointing to `/media`
5. Configure hardware transcoding (see above)
6. Connect Infuse: Settings > Add Library > Jellyfin > enter server URL

## Pocket ID Sign-in

Friends in Pocket ID's `app-jellyfin` group sign in with their Pocket ID account
through the [SSO plugin](https://github.com/K0lin/jellyfin-plugin-sso), the
maintained fork of the archived `9p4/jellyfin-plugin-sso`. Its 5.1.x releases
target Jellyfin 12. It works in the web UI. Apps and TVs sign in with
**Quick Connect**: the app shows a code, and the person enters it under
**Profile → Quick Connect** in a browser signed in through Pocket ID. Apps
show the login page in a built-in browser that can't use passkeys, so the
Pocket ID button doesn't work inside them. Local Jellyfin accounts keep working alongside it.

The plugin's settings live in Jellyfin's config volume, set up once in the
dashboard. The relative login button keeps each browser on its starting
origin after Pocket ID authentication: `http://media.local` for LAN access
and `https://media.fultonhuffman.com` for public access. Existing installations
need the ordered [local SSO rollout](local-sso.md); merging this documentation
does not update dashboard settings.

For a new installation:

1. **Pocket ID → OIDC Clients → Add**: name `Jellyfin`, **Public Client** off,
   callback URLs `https://media.fultonhuffman.com/sso/OID/redirect/pocket-id`
   and `http://media.local/sso/OID/redirect/pocket-id`,
   allowed group `app-jellyfin`, PKCE on. Create a client secret.
2. **Dashboard → Plugins → Repositories**: add
   `https://raw.githubusercontent.com/k0lin/jellyfin-plugin-sso/manifest-release/manifest.json`,
   then install **SSO Authentication** from the catalog and restart Jellyfin.
3. **Plugins → SSO Authentication**, add an OpenID provider named exactly
   `pocket-id`. The name is part of the callback URL and the button's URL,
   and the plugin matches it exactly:
   - **OID Endpoint**: `https://auth.fultonhuffman.com`
   - **Client ID / Secret**: from step 1
   - **Enabled**, **Enable Authorization**: on
   - **Roles**: `app-jellyfin`; **Admin Roles**: `app-jellyfin-admin`; **Role Claim**: `groups`.
     The plugin sets each user's administrator flag from these groups at every
     sign-in, so grant admin by adding someone to `app-jellyfin-admin` in Pocket ID
   - **Scopes**: `groups`
   - **Enable All Folders**: on
   - **Scheme Override** and **Port Override**: empty. Set Jellyfin
     **Networking → Known Proxies** to `10.244.0.0/16` and restart before
     clearing the scheme override. This trusts all cluster pods; see the
     [local SSO rollout](local-sso.md). Public requests must retain their
     forwarded HTTPS scheme, while LAN requests retain HTTP
   - **Disable HTTPS**, **Do Not Validate Endpoints**, and **Do Not Validate
     Issuer Name**: off. The identity provider remains public HTTPS
4. **Dashboard → General → Branding → Login disclaimer**, for a sign-in button:
   ```html
   <form action="/sso/OID/start/pocket-id">
     <button class="raised block emby-button button-submit">Sign in with Pocket ID</button>
   </form>
   ```
5. **Dashboard → General → Branding → Custom CSS**, so the button matches the
   width of the sign-in buttons above it:
   ```css
   .loginDisclaimer {
     width: 100%;
   }
   .loginDisclaimer .button-submit {
     width: 100%;
     margin: 0;
   }
   ```

On a first sign-in with no link yet, the plugin uses the Jellyfin user whose
name matches the Pocket ID username, and creates one only if there is none.
That is how an existing account keeps its history and password: give it the
same name as the Pocket ID account and sign in once. The owner's account is
linked this way, so its password is the way in when Pocket ID is down (in
Bitwarden; Jellyfin has no second factor, so keep it long). The plugin's
`/SSOViews/linking` page does not link in 5.1.1: it clears the browser's
session before reading which user to link, then just signs in. Name every
other local account something nobody would choose in Pocket ID, since the
first Pocket ID user with that name takes the account over. Leave the
provider's **Default Provider** empty, or every sign-in switches the user to
Pocket ID-only and its password stops working.

Each friend gets a Jellyfin user on first sign-in. To revoke access, remove
them from `app-jellyfin` in Pocket ID **and** disable their Jellyfin user: Jellyfin
keeps its own sessions, so signed-in devices stay signed in until then.
