# Alarme Intelbras

Home Assistant custom integration for **Intelbras AN-24 Net** alarm systems.

> **Unofficial.** This project is not affiliated with, endorsed by or supported by Intelbras S/A.
> "Intelbras" and the Intelbras logo are trademarks of their owner and are used here only to
> identify the compatible hardware. It exists so owners can use their own panels with Home Assistant.

Communicates with the alarm panel over the AMT protocol via TCP — either through Intelbras cloud or locally via the optional proxy server.

## Features

- Arm / disarm / arm stay / panic
- Per-zone binary sensors (open, violated, stay, low battery)
- Energy (AC power) sensor
- PGM output switch
- Per-zone bypass/annulment switches
- Real-time push events for instant status updates
- Repair issues for RF supervision failures and low battery
- Diagnostics support

## Installation

### HACS (recommended)

1. Open HACS in Home Assistant
2. Go to **Integrations** > **Custom repositories**
3. Add this repository URL and select **Integration**
4. Install **Alarme Intelbras**
5. Restart Home Assistant

### Manual

Copy `custom_components/intelbras` to your Home Assistant `custom_components` directory and restart.

### Removal

1. Go to **Settings** > **Devices & Services** > **Alarme Intelbras**, open the ⋮ menu of the entry and select **Delete**.
2. Remove the integration in HACS (or delete `custom_components/intelbras`) and restart Home Assistant.
3. If you used the proxy: remove the router redirect first, so the panel talks to the Intelbras cloud again, then stop the proxy container.

## Configuration

Go to **Settings** > **Devices & Services** > **Add Integration** > **Alarme Intelbras**.

You will need:

| Field | Description |
|-------|-------------|
| Host  | Hostname or IP of the proxy server (default: `amt.intelbras.com.br`) |
| Port  | TCP port (default: 9009) |
| MAC   | Alarm panel MAC address |
| PIN   | Alarm panel PIN code |

### Options

After setup, you can configure additional options via **Settings** > **Devices & Services** > **Alarme Intelbras** > **Configure**:

| Option      | Description |
|-------------|-------------|
| Require PIN | When enabled, the PIN must be entered in the UI to arm/disarm. When disabled, the stored PIN is used automatically (default: enabled) |

### Changing settings later

- **Host, port, PIN, Require PIN**: **Settings** > **Devices & Services** > **Alarme Intelbras** > ⋮ > **Reconfigure**.
- **PIN changed on the panel**: the panel starts rejecting the stored PIN and Home Assistant asks for the new one (**Settings** > **Repairs**, "Authentication expired").

## Supported devices

- **Intelbras AN-24 Net** (shown in the app as ANM 24 NET). Tested with firmware 1.0.3.

Other Intelbras panels (AMT 2018, AMT 4010, AMT 8000, …) are untested.

## Entities

**Panel device**

| Entity | Type | Description |
|--------|------|-------------|
| *(panel name)* | Alarm control panel | Arm away, arm home (stay), disarm, trigger (panic). Arm home is only offered when at least one zone is a stay zone on the panel. |
| Energy | Binary sensor (diagnostic) | On while the panel has AC power. |
| PGM | Switch | The panel's PGM output. |
| Disable upstream notifications | Switch (config) | Only through the proxy: stops forwarding push events to the Intelbras cloud, so the Intelbras app stops sending phone notifications. |

**Zone devices**: one per zone enabled on the panel, named after the zone label.

| Entity | Type | Description |
|--------|------|-------------|
| *(zone name)* | Binary sensor | Zone open / closed. |
| Violated | Binary sensor (diagnostic) | The zone triggered the alarm. |
| Stay | Binary sensor (diagnostic) | The zone is a stay zone (ignored when armed home). |
| Low battery | Binary sensor (diagnostic) | Wireless sensor battery low. |
| Annulled | Switch (config) | Bypass the zone, so arming ignores it. |

**Repairs**: RF supervision failure (per zone), low battery (per zone), panel battery low, and burglary (per zone; its fix flow disarms the alarm).

## How data is updated

- Home Assistant keeps one TCP connection to the panel (through the cloud or the proxy) and reads its status **every 5 seconds**.
- The panel also **pushes events** (arm, disarm, burglary, power, battery, PGM), which update entities immediately.
- Panel and zone names are re-read every 30 minutes and after a reconnect; the panel's event log is read at startup and after a reconnect, to restore open repair issues.
- If the connection drops, entities become unavailable and the integration reconnects every 5 seconds.

## Use cases

- Get a phone notification when the alarm is triggered, or when the panel loses AC power.
- Arm the alarm when everyone leaves home, or at night (arm home).
- Turn the PGM output on and off (e.g. a light or gate) from Home Assistant.
- Bypass a faulty wireless sensor until its battery is replaced.

## Examples

Notify when the alarm is triggered (replace the entity IDs and the notify action with yours):

```yaml
automation:
  - alias: "Alarm triggered"
    triggers:
      - trigger: state
        entity_id: alarm_control_panel.anm_24_net
        to: triggered
    actions:
      - action: notify.mobile_app_my_phone
        data:
          message: "The alarm was triggered!"
```

Arm away when everyone leaves (with **Require PIN** off, no code is needed):

```yaml
automation:
  - alias: "Arm when everyone leaves"
    triggers:
      - trigger: state
        entity_id: zone.home
        to: "0"
    actions:
      - action: alarm_control_panel.alarm_arm_away
        target:
          entity_id: alarm_control_panel.anm_24_net
```

## Known limitations

- Arm away and arm home (stay) are the only arm modes; the panel's partitions are used to encode them, so real partition setups are not supported.
- Through the Intelbras cloud the panel accepts **one client at a time**: while the Intelbras app is connected, Home Assistant gets "other device connected" and keeps retrying. The proxy avoids this.
- A zone disabled on the panel has its device removed the next time the integration loads (startup or reload). Areas and custom names of that zone are lost; re-enabling the zone adds it back as new.
- Up to 24 zones and one PGM output.

## Troubleshooting

- **"Failed to connect" during setup**: check host and port; check the MAC address; with the cloud, check the panel is online in the Intelbras app (and close the app, see above); with the proxy, check the router redirect sends the panel to the proxy.
- **"Invalid authentication"**: the PIN is wrong. If it changed on the panel, use the "Authentication expired" repair or **Reconfigure**.
- **All entities unavailable**: the connection to the panel is down. Check the logs, and the proxy logs if you use it.
- **One zone unavailable**: either it lost RF contact with the panel (see **Repairs**) or the zone is disabled on the panel.
- **Debug logs**: add this to `configuration.yaml` and restart, or use **Enable debug logging** on the integration page:

  ```yaml
  logger:
    logs:
      custom_components.intelbras: debug
  ```

- **Diagnostics**: on the integration page, ⋮ > **Download diagnostics** gives the panel status, zone names and recent events (the PIN is not included). Attach it to bug reports.

## Proxy Server (optional)

The integration works out of the box via Intelbras cloud (`amt.intelbras.com.br:9009`). The proxy server is optional — it intercepts the alarm's outbound connection so Home Assistant can communicate with the panel locally, reducing latency. It also maintains the upstream connection to Intelbras cloud, so the original app keeps working.

### Running the proxy

From the `proxy/` directory:

```bash
docker compose up -d
```

This builds and starts the proxy server listening on port `9009`.

### Network setup

The alarm panel must be redirected to the proxy server instead of the Intelbras cloud. Configure a port forwarding / DNAT rule on your router to redirect the alarm's outbound traffic on port `9009` to the machine running the proxy.

Example OpenWrt firewall rule (`/etc/config/firewall`):

```
config redirect
    option dest '<DEST_ZONE>'
    option target 'DNAT'
    option name 'Redirect-Alarme-Server'
    option src '<SRC_ZONE>'
    option src_dport '9009'
    option dest_ip '<PROXY_SERVER_IP>'
    list proto 'tcp'
    option family 'ipv4'
    list src_mac '<ALARM_PANEL_MAC>'
    option dest_port '9009'
```

Replace the placeholders:

- `<SRC_ZONE>` — the firewall zone where the alarm panel is connected (e.g. `lan`, `iot`)
- `<DEST_ZONE>` — the firewall zone where the proxy server is running (e.g. `lan`, `server`)
- `<PROXY_SERVER_IP>` — IP of the machine running the proxy
- `<ALARM_PANEL_MAC>` — your alarm panel's MAC address

## Requirements

- Home Assistant 2026.12.0+
- Intelbras AN-24 Net alarm panel
- Optional: the proxy server on the local network, and a router that can redirect the alarm's traffic to it (see above)

## License

MIT. See [LICENSE](LICENSE).
