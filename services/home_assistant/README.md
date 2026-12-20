# Home Assistant → Trails staff tracking

Sends staff Meshtastic positions to the Trails map **directly from Home Assistant**.
No MQTT broker and no separate bridge program are needed.

```
Staff radios ──mesh──> USB node on the HA Pi ──> Meshtastic integration
   (device_tracker.* entities) ──> automation + rest_command ──HTTPS──> /trails/api/locations/
```

It works with the Meshtastic integration over **serial/USB, TCP, or Bluetooth**
(written for the entity layout of `netnutmike/homeassistant-meshtastic`, based on the
official integration 0.6.1). Each staff radio that reports a position appears in Home
Assistant as a `device_tracker` entity with `latitude`, `longitude`, `gps_accuracy`, and an
`altitude` attribute.

## 1. Django server

1. In **Trails → Staff Positions → Check Home Assistant link → Configure receiver**, set the
   **Public Django base URL** to an address Home Assistant can reach, such as
   `https://ranch.example.com` or a ranch LAN address such as `http://192.168.1.25:8000`.
   Do not use `127.0.0.1` or `localhost`; those point to the Home Assistant Pi itself.
2. Select **Generate new token** and copy the displayed `guestranch_location_api_auth` line
   into Home Assistant's `secrets.yaml` immediately. Django stores only a SHA-256 hash and
   the last four characters; the full token cannot be retrieved after leaving the page.
   Generating another token immediately invalidates the previous web token.
3. In **Django admin → Staff Trackers**, add one tracker per radio:
   - **Device ID**: the Home Assistant entity ID, e.g. `device_tracker.grace_radio`
     (find it in Developer Tools → States, filter `device_tracker.`).
   - **Employee**: the staff member carrying that radio.
4. In **Group Management**, give the right groups **Staff Tracking** access. Staff Tracking
   write access is required to configure the receiver.

The web-configured token takes precedence over `TRAILS_LOCATION_API_TOKEN`. If you remove
the web token, Django falls back to the environment value; if neither exists, the API returns
HTTP 503. Set `TRAILS_LOCATION_API_REQUIRE_HTTPS=True` in production.

If you rename an entity in Home Assistant, update its Device ID in Django too.

### Optional web connection check

To compare Home Assistant's current radio positions with the latest positions stored by Django, Django needs a Home Assistant URL and a long-lived access token. In Home Assistant, open your user profile → **Security** → **Long-Lived Access Tokens** and create one (a dedicated, non-admin Home Assistant user is best).

**From the web interface (easiest):** with **Staff Tracking** write access, open **Trails → Staff Positions → Check Home Assistant link → Connection settings**. Enter the URL, paste the token, and choose SSL verification and timeout. **Save and run check** stores the settings and runs the check straight away.

- The token is stored in the Django database and is never shown again. Leave the token box blank to keep the saved one. You must re-enter it whenever you change the URL, so a saved token is never sent to a different server.
- Database backups contain the token, so keep them private.
- Saved web settings replace the environment variables below as a whole. **Remove saved settings** on the same page switches back to the environment variables.

**Or from the server environment:** set these variables and restart the application:

- `TRAILS_HOME_ASSISTANT_URL`: the Home Assistant base URL, e.g. `https://homeassistant.example.com` or `http://192.168.1.10:8123`.
- `TRAILS_HOME_ASSISTANT_TOKEN`: the Home Assistant long-lived access token. The Trails pages never display it.
- `TRAILS_HOME_ASSISTANT_VERIFY_SSL`: defaults to `True`; set to `False` only for a trusted LAN test with a self-signed certificate.
- `TRAILS_HOME_ASSISTANT_TIMEOUT_SECONDS`: defaults to `5` seconds.

With **Staff Tracking** read access, open **Trails → Staff Positions → Check Home Assistant link**. The page checks the API, compares registered radios, lists unregistered `device_tracker` entities, and shows the position receiver URL and whether its token comes from the web interface or server environment. A loopback warning means you must configure a reachable base URL before using it from Home Assistant. The check page never writes to Home Assistant or sends Home Assistant data anywhere except the page response.

## 2. Home Assistant

1. Enable packages in `/config/configuration.yaml` (skip if you already have this):
   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```
2. Copy `guestranch_trails.yaml` to `/config/packages/guestranch_trails.yaml`.
3. Add the values shown after generating a token to `/config/secrets.yaml`, or use this shape:
   ```yaml
   guestranch_location_api_url: "https://ranch.example.com/trails/api/locations/"
   guestranch_location_api_auth: "Bearer <token generated in the Django receiver settings>"
   ```
4. In the package, replace the example entities under `triggers → entity_id` with your
   staff radios. Only list staff radios: this keeps phones and other trackers out of Django.
5. Developer Tools → YAML → **Check configuration**, then restart Home Assistant.

## 3. Check it

- Move a staff radio (or wait for its next position broadcast).
- **Settings → Automations → "Guest Ranch: send staff radio positions to Trails" → Traces**
  shows each run and the API response.
- A successful response is `{"status": "updated", ...}`. A failed one is also written to
  **Settings → System → Logs** under `guestranch_trails`.
- Open a trail in Django: the radio appears as a marker in the staff table and on the map.

| Response | Meaning |
| --- | --- |
| `401` | The `Bearer` token in `secrets.yaml` doesn't match the active web or environment token. |
| `403 Unknown or inactive device` | The entity ID isn't registered (or is inactive) under Staff Trackers. |
| `403 HTTPS is required` | `TRAILS_LOCATION_API_REQUIRE_HTTPS=True` but the URL is `http://`. |
| `400 'observed_at' is too far in the future` | The Home Assistant Pi's clock is wrong; enable NTP. |
| `503` | No web or environment receiver token is configured in Django. |
| `"status": "ignored"` | An older or duplicate position; harmless. |

### Local testing from the development PC

The HA Pi can't reach `127.0.0.1` on your PC. Run Django on your LAN address instead:
```
$env:TRAILS_LOCATION_API_TOKEN='<token>'
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
```
Then use `http://<PC LAN IP>:8000/trails/api/locations/` as `guestranch_location_api_url`
(allow port 8000 through Windows Firewall). Use HTTPS for anything beyond testing.

## How it behaves

- **Only real moves are sent.** The automation fires when latitude, longitude, or altitude
  changes. Battery-only updates are skipped. A rider who stands completely still
  (no altitude jitter either) eventually shows as **stale** on the map
  (`TRAILS_STAFF_STALE_SECONDS`, default 15 minutes).
- **Restarts don't fake fresh positions.** Updates where the entity was previously
  `unavailable`/`unknown` (for example after a Home Assistant restart) are skipped.
- **Timestamp.** The integration doesn't expose the radio's GPS fix time, so `observed_at`
  is when Home Assistant received the position. Over a mesh that's usually seconds behind.
- **Accuracy.** `gps_accuracy` reflects the channel's **position precision** setting, not
  the GPS receiver's error. Full precision reports `0`, which is sent as "unknown". Set the
  staff channel's position precision to full (or high) so markers aren't shown as low accuracy.
- Django keeps only the latest position per radio; there is no movement history.

This is not emergency-grade tracking: positions depend on the mesh reaching the HA node.

## Security notes

- Keep tokens only in `secrets.yaml`, the server environment, or the Trails connection settings page, never in this repository.
- Integration versions up to 0.6.x (official) may write node private keys, MQTT passwords,
  and channel keys into entity attributes. Check Developer Tools → States for `meshtastic`
  entities. If secrets are visible, they are also in Home Assistant history and backups.
