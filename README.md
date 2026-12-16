<p align="center">
  <img src="docs/bask-logo.svg" width="190" alt="Bask">
</p>

<p align="center">
  <b>At-a-glance temperature &amp; humidity monitoring for your animal room.</b><br>
  Reads your Bluetooth thermo-hygrometers, groups them by enclosure, and tells you from across the room whether your husbandry is good.
</p>

<p align="center">
  <a href="#license"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-F2A516"></a>
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-blue">
  <img alt="Self-hosted" src="https://img.shields.io/badge/self--hosted-Docker-A8B7A1">
  <a href="https://animalroom.app/bask/"><img alt="Website" src="https://img.shields.io/badge/website-animalroom.app%2Fbask-E39A13"></a>
  <a href="https://ko-fi.com/jlyfshhh"><img alt="Support Animal Room on Ko-fi" src="https://img.shields.io/badge/Ko--fi-support%20Animal%20Room-FF5E5B?logo=ko-fi&logoColor=white"></a>
</p>

---

Bask is a small, self-hosted dashboard for reptile/amphibian keepers (or anyone with [Govee H5075](https://a.co/d/0f8luxOE) sensors). It listens to your sensors over Bluetooth, checks each enclosure against **per-species day/night ranges**, and shows a big green "all good" — or a red alert that names exactly what's wrong.

It runs as a Docker container on an inexpensive **Raspberry Pi** — a Pi 4,
Pi 3B+, Pi 5, or Zero 2 W all work great. The Pi only scans and serves; any
phone, tablet, or browser displays it. Core sensor monitoring needs no cloud,
account, or ongoing internet connection.

> **The idea:** walk into your animal room and know instantly — *green or not green* — whether everything's okay. Details are a tap away; status is readable from the doorway.

![Bask dashboard with example data](docs/dashboard.svg)

> 🆕 **New to Raspberry Pi?** The **[beginner's setup guide](docs/SETUP.md)** takes you from a working Raspberry Pi OS card to a dashboard in about 20 minutes—and includes fresh-card instructions if you need them. Nothing assumed.

## Features

- 📡 **Passive Bluetooth scanning** — no pairing, no cloud, no Govee account. Reads the sensors' broadcast advertisements locally.
- 🟢 **At-a-glance status banner** — big green "all good", or a red banner that names the out-of-range enclosure and metric.
- 🦎 **Enclosures + per-species ranges** — group a warm-side and cool-side sensor per enclosure; each species has its own acceptable temp/humidity ranges.
- ☀️🌙 **Day / night ranges** — set different ranges for heat-on vs. heat-off (configurable schedule). The dashboard switches automatically and shows which set is active.
- 🔋 **Battery + signal monitoring** — warns before a sensor dies or drops off.
- 🌡️ **Herpstat thermostat monitoring** *(optional)* — add [Herpstat SpyderWeb](https://www.spyderrobotics.com/) thermostats by IP and see each output's live probe temp, setpoint, output %, and alarms in a compact strip. Hidden entirely until you add one.
- ❄️ **Animal-room climate** *(optional)* — connect a Cielo Breez Max and see the room temperature, humidity, mini-split mode, and setpoint in a small dashboard-corner card.
- 🌀 **Bluetooth ceiling fan** *(optional)* — light on/off, six fan speeds, forward/reverse, and optional automatic speed from the room and enclosure temperatures for FanLamp Pro–family fans (the kind sold with apps such as "Smart Fan Light Master"), straight from the Pi with no phone app or cloud.
- 💧 **Animal-room humidifier** *(optional)* — connect a Levoit Classic 300S through VeSync and see live humidity, power, mode, target, mist level, and low-water status without giving Bask control of the device.
- 📲 **Phone alerts** *(optional)* — get a notification on your phone when an enclosure goes out of range or a sensor drops off. Two-minute setup with the free [ntfy](https://ntfy.sh) app; the Pi only sends outbound, so nothing is exposed.
- 📱 **Installs like an app** — add Bask to your phone or tablet's home screen and it launches fullscreen with its own icon, like a native app.
- 📸 **Privacy-safe room updates** — make a shareable status image without uploading anything. Enclosure names are hidden unless you explicitly include them; readings, sensor IDs, network details, credentials, and history never appear.
- 👆 **Touch-first UI** — built for a wall-mounted touchscreen, with proximity pairing (hold a sensor near the host to add it).
- 🪶 **Tiny footprint** — two small Python processes and a vanilla-JS frontend. No build step, no framework, no database server.

## How it works

```
  Govee H5075 sensors          Host (e.g. Raspberry Pi)          Any display
  (in your enclosures)     ┌──────────────────────────────┐    (tablet / browser /
                           │  scanner ──writes──┐         │     smart display)
   temp / humidity / batt  │  (owns Bluetooth)  ▼         │
        │  BLE adverts     │              readings.db     │  HTTP   ┌────────────┐
        └────────────────▶ │  web server ──reads─┘        │ ◀───────│  browser   │
                           │  (FastAPI + serves the UI)   │  :8080  └────────────┘
                           └──────────────────────────────┘
```

Two processes share one SQLite file so they never contend for the Bluetooth radio:

- **`scanner/`** — the only component that touches Bluetooth. Passively listens for Govee advertisements, decodes temperature/humidity/battery, and writes them to `readings.db`.
- **`server/`** — does no Bluetooth. Reads the database, evaluates each enclosure against its species' (day or night) ranges, and serves the dashboard + JSON API.
- **`frontend/`** — a plain HTML/CSS/JS dashboard served by the web server.

## Hardware

Bask is hardware-agnostic — adapt it to whatever you have:

- **Any current Raspberry Pi running 64-bit Raspberry Pi OS — Lite is recommended.** Bask needs about 240 MB free across its two containers, so a **Pi Zero 2 W** is enough for Bask on its own; a **Pi 4** or **Pi 5** gives room to add Shed later. Many Pi kits already include a prepared OS card. *(The original ARMv6 Pi Zero W / Pi 1 are too slow and are not supported.)* Any other 64-bit Debian or Ubuntu machine with a BLE adapter works too, and macOS works for development. Bluetooth scanning needs Linux — the scanner talks to BlueZ, so Windows is not supported.
- **One or more Govee H5075** sensors (other Govee BLE thermo-hygrometers that broadcast readings may also work).
- **A display** — an old tablet or phone, a monitor on the host, a smart display, or just any browser on your network.

## Install

### Easiest — one line on Raspberry Pi OS

If your Pi already boots into Raspberry Pi OS, connect it to your network, open
Terminal on the Pi (or connect with SSH), and paste:

```bash
curl -fsSL https://animalroom.app/bask/install.sh | bash
```

This installs Docker when needed, enables Bluetooth passive scanning and local
hostname discovery, and runs Bask as restart-safe containers with its settings and history in
`~/bask/data`. When it finishes it prints your dashboard URL —
`http://<hostname>.local:8080`. Run the same command again any time to update.
Updates are staged and validated first, create and verify a private config plus
SQLite backup, and restore the prior images, configuration, database, and
per-service running state if startup or health verification fails.

New to Raspberry Pi or unsure what “open Terminal” means? The
**[beginner's setup guide](docs/SETUP.md)** walks through the supplied-card and
fresh-card paths, enabling SSH, installation, and first sensor setup.

Already running the former systemd/virtualenv version? The installer stops the
old services, takes a timestamped backup (including a consistent SQLite
snapshot), migrates the settings and history, and starts the container.

### Manual Docker install

The one-line installer above is the supported path — it sets ownership, loads
the scanner's AppArmor profile, and validates each release before switching to
it. Set it up by hand only if you want to; the two steps that matter are getting
the shared data directory's ownership right and, on Ubuntu-family hosts, loading
the AppArmor profile. Miss the first and the root scanner wins the first-start
race and writes root-owned files the non-root web service cannot read.

With Docker Engine and the Compose plugin installed:

```bash
mkdir -p ~/bask && cd ~/bask
curl -fsSLO https://raw.githubusercontent.com/jlyfshhh/bask/main/compose.yaml
curl -fsSL https://raw.githubusercontent.com/jlyfshhh/bask/main/.env.example -o .env
# Run the web service as you, so it — not the root scanner — creates the shared
# files in a directory you own. The scanner stays root (BlueZ requires it) and
# writes into those files through CAP_DAC_OVERRIDE.
sed -i "s/^BASK_UID=.*/BASK_UID=$(id -u)/; s/^BASK_GID=.*/BASK_GID=$(id -g)/" .env
mkdir -p data backups
docker compose up -d
```

Bask is published as a prebuilt multi-architecture image, so this downloads a
container rather than building one. To build from a checkout instead, clone the
repository and use the dev overlay:

```bash
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
```

On Linux, enable BlueZ's reliable passive scanning mode once:

```bash
sudo sed -i 's/^#*Experimental = .*/Experimental = true/' /etc/bluetooth/main.conf
sudo systemctl restart bluetooth
sudo apt install -y avahi-daemon bluez rfkill
```

On an Ubuntu-family host, AppArmor mediates D-Bus, and the `docker-default`
profile does not mention it, so the scanner's first call to BlueZ is denied and
no readings arrive. Load the shipped profile once and point the scanner at it —
Debian and Raspberry Pi OS do not need this:

```bash
curl -fsSL https://raw.githubusercontent.com/jlyfshhh/bask/main/deploy/apparmor/bask-scanner \
  | sudo tee /etc/apparmor.d/bask-scanner >/dev/null
sudo apparmor_parser -r /etc/apparmor.d/bask-scanner
echo 'BASK_SCANNER_APPARMOR=bask-scanner' >> .env
docker compose up -d
```

Then open `http://<hostname>.local:8080` (or `http://<host-ip>:8080`) in any browser, and tap **⚙ Manage → Sensors → Pair by proximity** to add your sensors.

## Updating

Re-run the one-line installer. It validates the new release in a temporary Git
worktree before touching the running service, then pulls the new image while
leaving `~/bask/data` in place:

```bash
curl -fsSL https://animalroom.app/bask/install.sh | bash
```

Settings has a **💾 Download backup** button. It writes an explicit list of
portable settings — sensors, enclosures, species, thermostats, and preferences —
and by construction contains no Head Keeper record, session secret, ntfy topic,
or integration credential. Restoring one never changes authentication: the key
and the private topic on the machine you restore onto are kept as they are.

Before every update, the installer uses `scripts/backup.sh` to create and verify
a private, machine-local archive containing deployment settings, application
configuration, SQLite history, and configured integration credentials. The
same script can be run manually. Keep
those archives to yourself. Storage defaults beneath `~/bask`; external mounts
require an explicit opt-in and are never recursively re-owned by the installer.

## Configuration

Everything lives in the persistent `data/` directory (`config.json` plus
`readings.db`). You don't need to hand-edit it — the **Manage** screen in the UI does it all:

- **Sensors** — discovered Govee devices you've named.
- **Enclosures** — a name + species + which sensor is the warm and cool side.
- **Species** — acceptable ranges, each with a **day** set and an optional **night** set. The day/night schedule (e.g. 8am–8pm) is in **Settings**.
- **Thermostats** *(optional)* — Herpstat SpyderWeb units to monitor, by IP. See below.
- **Settings** — °F/°C, stale-after timeout, low-battery threshold, and the daytime-hours window.

`config.example.json` ships with day/night ranges for eight common species as a starting point — see the disclaimer below.

## Herpstat thermostats (optional)

If you run [Herpstat SpyderWeb](https://www.spyderrobotics.com/) thermostats, Bask can show each unit's outputs — live probe temperature, setpoint, output %, and any alarms — in a compact strip above the enclosure grid. It reads each unit's built-in status page over your LAN; there's no cloud and nothing to install on the thermostat. When adding one, choose the temperature unit configured on that Herpstat. This is separate from Bask's display preference and keeps the long-term climate log accurate. **If you don't add any, the strip never appears.**

**1. Enable the status page on each thermostat.** Bask reads `http://<unit-ip>/RAWSTATUS`, which is off by default. In the unit's network/web settings (via its touchscreen or the Spyder app), turn on the web **status page** (sometimes labelled "web enabled" / "status"). To confirm it's on, open `http://<unit-ip>/RAWSTATUS` in a browser — you should see a page of JSON. A static IP or DHCP reservation for each unit is recommended so its address doesn't change.

**2. Add it in Bask.** Go to **⚙ Manage → Thermostats → + Add**, enter the unit's IP, and tap **⚡ Test connection** to verify before saving. Bask polls each unit every few seconds and caches the result, so an offline or slow unit never stalls the dashboard. Output names come straight from the thermostat, so naming an output after its enclosure (e.g. "Ball Python") lines the strip up with your cards.

### Cielo Breez Max animal-room climate (optional)

Bask can also show a compact, read-only room-climate card from a Cielo Breez Max. Go to **⚙ Manage → Thermostats → Animal room climate → Connect** and paste a Cielo Connect API key. If the account has multiple controllers, choose which one represents the animal room.

Cielo permits an API key to be used only once and currently limits generation to three keys per month. Bask therefore saves the resulting access token and reuses it across restarts. Generate a fresh key, submit it once, and do not revoke it while Bask is using it. The integration polls Cielo's cloud about every two minutes, so it requires internet access; an outage only marks the card stale and never affects enclosure sensor monitoring.

The integration is deliberately **status-only**: Bask cannot turn the mini-split on/off or change its mode or setpoint. The API key and token are stored in `cielo-secrets.json` inside Bask's private data directory with owner-only file permissions. They are excluded from Git, Docker build context, and portable Manage-page exports. The private `scripts/backup.sh` filesystem archive includes them with owner-only permissions so a full server restore can preserve the integration; protect that archive like any other credential backup.

See Cielo's [Breez Max integration instructions](https://support.cielowigle.com/hc/en-us/articles/40965394269079-How-to-integrate-Home-Assistant-with-Breez-Max) for where to generate a Cielo Connect key.

### Levoit Classic 300S room humidifier (optional)

Go to **⚙ Manage → Thermostats → Animal room humidifier → Connect** and sign in with a regular VeSync email/password account that can access the humidifier. If the account contains more than one supported humidifier, choose the animal-room device after connecting.

**If the owner account uses Sign in with Apple or Google:** third-party VeSync libraries cannot use that social-login flow, and you must never enter your Apple/Google password into Bask. Create a separate VeSync account using an email address and a unique VeSync password, then share the humidifier to it using VeSync's family/friend device-sharing feature. Enter only that dedicated account in Bask.

Bask shows current humidity, power, mode, target humidity, mist level, connectivity, stale data, and a low-water warning. The integration is deliberately **status-only**: it cannot turn the humidifier on/off or change its settings. VeSync does not provide a supported local connection for this model, so status updates use the VeSync cloud about every two minutes and require internet access.

The account login and reusable token are stored in `vesync-secrets.json` and `vesync-token.json` inside Bask's private data directory with owner-only permissions. Both are excluded from Git, Docker build context, and portable Manage-page exports. The private `scripts/backup.sh` archive includes them so a full server restore can preserve the connection; protect that archive like any other credential backup.

### Bluetooth ceiling fan (optional)

Many inexpensive Bluetooth ceiling fans with a light (sold with phone apps such as "Smart Fan Light Master" or "FanLamp Pro") never connect to the phone at all: the app broadcasts a short scrambled Bluetooth advertisement and the fan obeys any remote it has been paired with. Bask can be that remote. The protocol work comes from the MIT-licensed [ha-ble-adv](https://github.com/NicoIIT/ha-ble-adv) project.

1. Turn it on: `echo 'COMPOSE_PROFILES=fan' >> .env && docker compose up -d`. This starts the separate `bask-fan` container; nothing changes if you never do this.
2. A **Ceiling fan** card appears in the dashboard header. Tap it, open **Pair this Bask with the fan**, tap **Start pairing**, then switch the fan off at the wall for 10 seconds and back on within a minute.
3. Use the card for light, speed 1–6 or off, and direction.

**Automatic speed** (off until you turn it on in the fan card) sets speed and direction from the room temperature the Cielo mini-split reports, checked once a minute. With the default rules the fan is never off, so the room always has some air movement: below 75°F it runs in reverse at speed 1, pushing warm ceiling air down without a draft; from 75°F it runs forward at one speed per degree, up to 6. Setting the minimum speed to 0 instead leaves the fan off from 74 to 75°F. Three or more enclosures whose cool side is over its maximum add one speed, any enclosure whose cool side is under its minimum caps the speed at 2 (warm sides are left to their heaters and thermostats), and nights cap it at 3. Changing the fan by hand pauses automation for two hours, and speed changes at least five minutes apart. The light is never changed automatically. Every number is editable under **Automatic speed rules** (in °F), and the climate log records the fan's speed, who was in control, and each automatic change with its reason, so the rules can be tuned against what the room actually did.

The fan never transmits, so the card shows what Bask last *sent*. The wall switch or the phone app can change the fan without Bask knowing. Operating the fan needs the Head Keeper key when one is set. Bask's remote identity lives in `fan-remote.json` (root-only, excluded from Git, the Docker build context and Manage-page exports, included in `scripts/backup.sh` so a restore keeps the pairing); anyone holding it could operate the fan.

`bask-fan` is the one Bask service on the host network: Linux creates Bluetooth sockets only in the host's network namespace, and BlueZ's own advertising API is rejected by the Raspberry Pi's controller, so it issues raw HCI advertising commands. It listens on nothing, has no D-Bus, a read-only filesystem, and only `NET_RAW` and `DAC_OVERRIDE`. The network-facing web service still never touches Bluetooth; it drops requests into `/data/fan-queue/`.

## Phone alerts (optional)

Bask can ping your phone when an enclosure goes out of range, loses signal, or recovers. It uses [ntfy](https://ntfy.sh), a free open-source notification service: Bask generates a private, random topic for your install, and the Pi **posts outbound only** — nothing on your network is exposed, and Bask still needs no account.

Setup takes about two minutes: **⚙ Manage → Settings → Set up phone alerts**, install the free ntfy app (App Store / Google Play), and scan the QR code Bask shows you. Tap **Send test** to confirm. Alerts fire on status *transitions* (in-range → out-of-range and back), so you get one ping per event, not a flood. If something else goes wrong in an enclosure that is already in alert, you get a "now also" ping for it. Each alert names the enclosure and species, the side and reading, the target and how far off it is, and how long it has been out, plus a likely cause when a connected thermostat or room unit offers one.

> Your topic name is effectively a password — anyone who knows it can see your alerts (enclosure names and readings only). Bask generates a long random one; keep it private. Self-hosting an ntfy server also works — set `ntfy.server` in `config.json`.

## Displaying it

- **Any tablet / phone / computer** — just open the URL. A cheap wall-mounted tablet makes an excellent always-on display. On a phone or tablet, use your browser's **Add to Home Screen** — Bask installs like an app and launches fullscreen.
- **A monitor on the host** — `kiosk.sh` launches a fullscreen browser (it prefers the lightweight [cog](https://github.com/Igalia/cog) WPE browser, with Chromium as a fallback). Rendering a browser on a very low-power host (e.g. Pi Zero W) is slow, so a separate display device is usually smoother. `kiosk.sh` loads `room.html?kiosk=1`, which opts the wall display into a 20:00–08:00 night blackout (append `&night=START-END` in 24-hour hours to change the window). Ordinary phone/browser visits to `room.html` (no `?kiosk=1`) stay live around the clock.
- **Smart displays** — anything with a web browser works. (For example, an Amazon Echo Show can open the URL in its Silk browser; `frontend/keep.js` includes a small same-origin keep-alive so Silk-class browsers don't time out — it activates only on that user-agent and is a no-op everywhere else.)

## Security

Bask is built for a **trusted local network**. Reading the dashboard is open to
anyone on that network on purpose — it is a wall display, and everyone in the
house should be able to glance at it. Changing the setup is not.

### Head Keeper key

A fresh install generates a **Head Keeper key**, prints it, and keeps a copy in
`~/bask/.env` (`grep BASK_KEEPER_KEY ~/bask/.env`). It is needed
to change sensors, enclosures, species ranges, thermostats, cloud integrations,
phone alerts, backups, and updates. The running application stores only a PBKDF2
hash of it and has no endpoint that returns it; the plaintext copy lives beside
the install's other settings in `.env`, mode 0600, which is what makes a lost key
recoverable instead of terminal.

- **The display stays open.** Every read the dashboard needs works without the
  key, so the wall display and everyone's phones are unaffected.
- Set, change, or remove it under **Manage → Settings**. Changing it requires
  the current key, and doing so signs out every other device.
- **Bask and Shed have separate keys.** Each app generates its own, and a Shed
  code will not unlock Bask. You can set Bask's key to match under **Manage →
  Settings** so the household has one to remember, but that is a step you take;
  rotating one never rotates the other.
- **Upgrading an existing install does not lock you out.** Installs with no key
  keep behaving exactly as before until you set one.

The key limits *changes*, not *viewing*. It is not a substitute for keeping the
port off the internet:

- **Don't expose it to the internet.** Don't port-forward `:8080` or put it on a public network.
- It binds to `0.0.0.0` so your wall display can reach it. Restrict it with a host firewall, an IoT VLAN, or by binding to a specific interface if you want tighter scoping.
- For remote access, use a **VPN** (e.g. WireGuard/Tailscale) or an authenticating reverse proxy — never the raw port.

What Bask does on its side:

- **No account, and no cloud unless you ask for one** — it never touches a Govee account. Bluetooth is receive-only for sensors: Bask listens to the advertisements they already broadcast and never connects to or pairs with them. The only thing Bask ever transmits is fan commands, and only if you turn on the optional ceiling-fan service. The optional Cielo, VeSync, and ntfy phone-alert integrations are the only parts that reach the internet. Their credentials or private topic stay in restrictive files inside the private data directory and are excluded from portable exports ([details](#levoit-classic-300s-room-humidifier-optional)). Your `config.json` (sensor IDs + enclosure names) is git-ignored.
- **Same-origin only** — the API sends no permissive CORS headers, so other websites can't read it or send it cross-origin writes.
- **Concurrent-edit safe** — every settings change is an atomic, owner-only
  file replacement guarded by a process-wide lock. The web app carries Bask's
  current revision with each change; if two phones edit the same snapshot, the
  stale one gets the latest setup and is asked to retry instead of silently
  overwriting the other person's work. Custom API clients should load
  `GET /api/manage-snapshot` and send its `revision` as `X-Bask-Revision` on
  setup-changing requests (`GET /api/config/revision` is also available).
  Successful writes return their exact new revision; missing and stale
  revisions return HTTP `428` and `409`, respectively.
- **XSS-safe rendering** — all user- and device-provided strings are HTML-escaped, including BLE advertisement names (so a crafted nearby device name can't inject script).
- **Validated input** — request payloads are length- and range-checked.
- **Separated containers, with an explicit host boundary** — the network-facing web container runs as your install UID with no Bluetooth/D-Bus mount, no Linux capabilities, and a read-only image filesystem. The scanner has no network stack or published ports and also has a read-only image filesystem, but stock BlueZ currently requires it to run as root with `CAP_DAC_OVERRIDE` and a direct host system-D-Bus socket for passive advertisement monitoring. Its only other host bind is the private `/data` directory. This is a materially smaller attack surface than giving the web service Bluetooth access, but it is not the isolation of a VM: only run images you trust and keep the Pi and Docker host updated.

## ⚠️ Husbandry disclaimer

The species ranges in `config.example.json` are **starting points compiled from public care resources, not veterinary advice.** Temperature and humidity needs vary by animal, age, and setup, and **sensor placement matters** (a probe at the basking spot reads hotter than the ambient air, which is usually what you want to alert on). **Verify everything against trusted sources and your own animals, and tune the ranges to your room.** Bask is a monitoring aid, not a substitute for proper research and care.

## Project structure

```
scanner/        BLE scanner — owns Bluetooth, writes readings.db
  scanner.py      main loop: passive scan + batched DB writes
  govee.py        H5075 advertisement decoding
  db.py           shared SQLite layer
server/
  app.py          FastAPI: JSON API, range evaluation, serves the frontend
fan/              optional ceiling-fan transmitter (bask-fan container)
  fanlamp.py      FanLamp Pro command encoder
  hci.py          raw HCI legacy advertiser
  fand.py         queue → broadcast loop
frontend/         vanilla HTML/CSS/JS dashboard (+ favicon, keep-alive)
config.example.json   copy to config.json
Dockerfile        portable multi-architecture Bask container
compose.yaml      service, Bluetooth D-Bus access, port, and persistent volume
get-bask.sh       one-line installer and safe legacy migration
deploy/install.sh installs Docker/BlueZ/mDNS and starts the container
scripts/backup.sh consistent settings + SQLite backup
start.sh          run scanner + web server together (local/dev)
kiosk.sh          optional fullscreen browser launcher for a host-attached screen
docs/SETUP.md     complete beginner's guide (Pi OS → one-line install → first sensor)
```

## Bask + Shed = Haven

Bask can run by itself, or alongside Shed:

| | Project | What it watches |
|---|---|---|
| ☀️ | **Bask** *(this repo)* | The environment — live temperature & humidity on a wall display |
| 🐍 | **[Shed](https://github.com/jlyfshhh/shed)** | The care — feeding, weights, enclosure work, and history for terrestrial animals |
| 🌿 | **Haven** | The combined room view — enclosure status and today's care in one glance |

Haven is not a third database. It is the secure, read-only room dashboard that
appears when Bask and Shed are installed together. The apps remain separate, so
either can still work independently and each keeps its own portable data.

Choose Bask, Shed, or the combined Haven setup from the
**[Haven installer](https://github.com/jlyfshhh/animal-room)**.

## Support Animal Room

Bask is free, open source, local-first, and has no telemetry. If it has helped
your animals—or you simply want to keep the project growing—a tip helps cover
test sensors, Raspberry Pi hardware, the domain, and compatibility work. Nothing
is locked behind payment.

<p align="center">
  <a href="https://ko-fi.com/jlyfshhh"><img height="40" alt="Support Animal Room on Ko-fi" src="https://img.shields.io/badge/Ko--fi-Support%20Animal%20Room-FF5E5B?style=for-the-badge&logo=ko-fi&logoColor=white"></a>
</p>

## License

MIT — see [LICENSE](LICENSE).

---

Built by **[jlyfshhh](https://github.com/jlyfshhh)**. I keep a room full of reptiles and amphibians — follow along on Instagram **[@thebioactivekeeper](https://instagram.com/thebioactivekeeper)** for the animals and bioactive builds behind this project. 🦎

> Built with the help of [Claude](https://www.anthropic.com/claude), Anthropic's AI assistant — from the Bluetooth decoding and the dashboard to this README. Reviewed, tested, and deployed by a human (me).
