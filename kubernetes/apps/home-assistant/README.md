# Home Assistant

Smart home platform for local control of IoT devices. Integrates with Kasa, Meross, SwitchBot, Matter, and many other ecosystems.

## Access

| Method | URL | Use Case |
|--------|-----|----------|
| LAN | `http://home.local` | Local access on home network |
| Public | `https://home.fultonhuffman.com` | Remote access via Cloudflare Tunnel |

## Components

| Component | Purpose |
|-----------|---------|
| Home Assistant | Core smart home platform |
| AirCast | AirPlay bridge for Chromecast speakers |
| Matter Server | Controller for Matter smart home devices |

## Network Configuration

Uses `hostNetwork: true` for device discovery:
- **mDNS/Bonjour** - Discovers HomeKit, Chromecast, ESPHome devices
- **SSDP** - Discovers UPnP devices (Kasa, Meross, Hue bridges)
- **Matter** - Local network discovery for Matter devices

The Matter Server also uses hostNetwork and communicates with Home Assistant via WebSocket at `ws://matter-server:5580/ws`.

## Storage

| PVC | Size | Storage Class | Backup |
|-----|------|---------------|--------|
| `home-assistant-config` | 5Gi | `config` | Daily (5 retained) |
| Matter Server data | 1Gi | `config` | Daily (5 retained) |

## Metrics

Exposes Prometheus metrics at `/api/prometheus`, which requires authentication. SigNoz scrapes it with a long-lived access token belonging to the non-admin `metrics` HA user, stored in Bitwarden and mounted into the collector by `kubernetes/infra/signoz-k8s-infra` (the `home-assistant` job in `presets.prometheus.scrapeConfigs`).

Keep "Can only log in from the local network" **off** for the `metrics` user. The collector may run on the remote node, whose requests reach HA from a Tailscale address (`100.64.0.0/10`); HA counts only private ranges as local and rejects the token from there.

## GitOps Packages

Home Assistant automations, scripts, and sensors are managed via GitOps using HA's [packages](https://www.home-assistant.io/docs/configuration/packages/) feature. Package files in `files/packages/` are automatically mounted into the container.

### Current Packages

| Package | Purpose |
|---------|---------|
| `gitops_config.yaml` | GitOps-managed config: frontend themes, Prometheus metrics endpoint |
| `light_effects.yaml` | Color cycling effects for smart bulbs |
| `network_sensors.yaml` | Network sensors |
| `sensor_fixes.yaml` | Temporary workarounds for upstream bugs |

### Adding a New Package

1. Create a YAML file in `files/packages/`:
   ```yaml
   # files/packages/my-feature.yaml
   automation:
     - alias: "My Automation"
       trigger:
         # ...
   ```
2. Commit and push - ArgoCD syncs automatically
3. Home Assistant reloads the package on restart

### Dashboard Buttons for Light Effects

Add buttons to your HA dashboard that set the `input_select.light_effect` entity. Example button:

```yaml
type: button
name: Rainbow
icon: mdi:looks
tap_action:
  action: call-service
  service: input_select.select_option
  target:
    entity_id: input_select.light_effect
  data:
    option: Rainbow  # Use any option from light-effects.yaml
```

Use `script.reset_lights_to_normal` to turn off effects and restore normal lighting.

## Integrations (UI-configured)

These integrations are configured through the Home Assistant UI and stored in the PVC. They cannot be GitOps-managed but are documented here for reference.

| Integration | Type | Notes |
|-------------|------|-------|
| Apple TV | Autodiscovered | |
| Backup | Built-in | Optional - Longhorn also backs up the PVC |
| Brother Printer | Autodiscovered | MFC-L2710DW |
| Eufy Robovac | Manual | |
| HACS | Manual | Custom components store |
| HomeKit Bridge | Manual | Expose HA entities to Apple Home |
| HomeKit Device | Autodiscovered | |
| IPP | Autodiscovered | Internet Printing Protocol |
| Matter | Manual | WebSocket: `ws://matter-server:5580/ws` |
| Mobile App | Manual | HA Companion app |
| MQTT | Manual | Broker: `mosquitto.mosquitto.svc` |
| Prometheus | Manual | Metrics endpoint |
| Sun | Built-in | Sunrise/sunset tracking |
| Thread | Manual | Matter networking |
| TP-Link Smart Home | Manual | Kasa devices |
| UPnP/IGD | Autodiscovered | |

## Initial Setup

1. Wait for ArgoCD to sync the app
2. Access `https://home-assistant.catfish-mountain.com` (requires Tailscale connection)
3. Create your admin account
4. Add integrations for your smart devices

## Adding Matter Devices

1. Go to Settings > Devices & Services > Add Integration
2. Search for "Matter"
3. Configure WebSocket URL: `ws://matter-server:5580/ws`
4. Commission devices through the Matter Server

## BLE Sensors (OpenMQTTGateway)

An M5Stack (ESP32-based board) running OpenMQTTGateway decodes BLE advertisements from Govee sensors and publishes to MQTT. Home Assistant auto-discovers these sensors.

### Flashing the M5Stack

1. Go to: https://docs.openmqttgateway.com/upload/web-install.html
2. Select **M5Stack** board type
3. Select **development** version for latest device support
4. Click "Install" and select the serial port
5. Choose "Erase device" to start fresh

### M5Stack Configuration

After flashing, the M5Stack creates a WiFi AP:

1. Connect to the `OpenMQTTGateway` WiFi network
2. Go to `192.168.4.1` in your browser
3. Configure:
   - **WiFi**: Your home network credentials
   - **MQTT Host**: `mosquitto.local` or `192.168.1.202`
   - **MQTT Port**: `1883`
   - **No username/password** (anonymous access enabled)

### Supported Devices

The Theengs decoder library supports many BLE devices including:
- Govee temperature/humidity sensors (H5074, H5075, H5106, etc.)
- Govee air quality monitors (H5106, H5140)
- SwitchBot devices
- Xiaomi/Mijia sensors
- Many more: https://decoder.theengs.io/devices/devices.html

## Pocket ID Sign-in

Friends sign in with their Pocket ID account (`auth.fultonhuffman.com`) when
they are in its `app-homeassistant` group. Config: `files/packages/auth_oidc.yaml`.

Setup, once:

1. In HACS, install **OpenID Connect** (`christiaangoossens/hass-oidc-auth`).
2. In Pocket ID, add an OIDC client: name `Home Assistant`, **Public Client**
   on, callback URLs `https://home.fultonhuffman.com/auth/oidc/callback` and
   `http://home.local/auth/oidc/callback`, allowed group `app-homeassistant`.
3. Put its client ID in `client_id` in `auth_oidc.yaml` and push. It isn't
   secret: a public client has none, and the ID shows in every sign-in URL.

To sign in to an existing Home Assistant user through Pocket ID (the owner's,
say), give it the same username as the Pocket ID account, add
`features: {automatic_user_linking: true}` to `auth_oidc.yaml`, sign in once
with Pocket ID, then remove the feature: while it is on, anyone whose Pocket
ID username matches a Home Assistant username gets that account. The user
keeps its password login, which is the way in when Pocket ID is down.

Each friend gets a new Home Assistant user on first sign-in, an admin only
if they are also in `app-homeassistant-admin`. To revoke access, remove them
from `app-homeassistant` in Pocket ID **and** deactivate their
user under **Settings → People → Users**: Home Assistant keeps its own
refresh tokens, so the app stays signed in until the user is deactivated.
