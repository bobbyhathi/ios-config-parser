# Router Configuration Parser

A desktop tool for parsing Cisco IOS/IOS-XE router configurations into
per-VRF data, monitoring live VPN/BGP state over SSH, and re-generating
clean, deployable Cisco IOS config extracts and JSON exports per VRF.

Built for day-to-day SD-WAN / VRF-lite operations work: pulling a VRF's
full config (definition, interfaces, NAT, ACLs, BGP, route-maps,
prefix-lists, IKEv2/IPsec crypto) back out of an 8,000+ line production
router config, in a form that's actually reviewable and redeployable.

## What it does

- **Parses** a Cisco IOS running-config (from a file or a live device) into
  structured per-VRF data: VRF definitions, interfaces, NAT rules, ACLs,
  BGP config, route-maps/prefix-lists, IP SLA/tracking, and IKEv2/IPsec
  crypto (keyrings, policies, profiles, transform-sets).
- **Classifies** each VRF's site role from the BGP communities its
  route-maps set: `<asn>:6300` is Primary, `<asn>:6200` Secondary. The
  number must match exactly (`65000:63000` is neither).
- **Connects to live devices** over SSH (directly, or through a jumphost
  with Paramiko + Netmiko) to pull running config and check VPN/BGP status.
  Every connection checks the far end's SSH host key (see
  [SSH host keys](#ssh-host-keys)), and passwords can come from the system
  keychain instead of `devices.json` (see
  [Passwords in the keychain](#passwords-in-the-keychain)). **Connect**
  opens one session and keeps it for **Get Config**, the status refreshes
  and the Command Executor; closing it also closes its jumphost session.
- **Stays responsive.** Device commands, refreshes and the Multi-Device
  analysis run in the background, so the window never freezes while a
  device answers; only the Tk thread touches the window. Commands on one
  device connection are sent one at a time, whichever tab sends them.
- **Re-generates output** per VRF: a clean Cisco IOS config extract, a JSON
  export, and a rollback script that removes the VRF and everything only it
  uses. Anything another VRF or the global configuration still uses is kept
  and listed, with why; removal runs top-down so nothing is removed while
  something still points at it. Read it before running it: it drops the
  VRF's tunnels and BGP peers.
- **Removes secrets** before parsing: pre-shared keys, enable and user
  secrets, BGP passwords, SNMP communities and server keys become
  `<REMOVED>` in every output (extracts, preview, JSON, the global summary
  and the debug dump), and each output file says so. Untick **Remove
  secrets** in the main window to keep them, for instance to rebuild a VRF
  on another router; keep those files private. The list of commands is
  iosstd's: a secret in a command it doesn't know passes through.
- **Monitors** live VPN sessions, IPsec SAs, BGP neighbor state and traffic
  counters across one or more connected devices at once.

See [`sample_configs/sample-edge-router-config.txt`](sample_configs/sample-edge-router-config.txt)
for a fully synthetic example input, and [`vrf_outputs/`](vrf_outputs/) for
the output the tool actually produced from it (Cisco IOS extract, JSON, and
the global IKEv2/IPsec summary) -- see [Sample data](#sample-data) below.

## Architecture

The original single-file prototype has been split along its existing class
boundaries into focused modules:

| Module | Responsibility |
|---|---|
| `iosstd_adapter.py` | Decides which lines belong to each VRF, using [iosstd](https://github.com/bobbyhathi/ios-config-standardizer), and sorts them into the per-VRF data the app reads |
| `rollback.py` | The VRF rollback script: what to remove, what to keep, and in which order |
| `config_parser.py` | The per-VRF data structure, plus the router-wide block lists used for the global IKEv2/IPsec summary |
| `vrf_manager.py` | Site-role classification and VRF summaries |
| `vpn_monitor.py` | Parses live `show crypto session` / `show crypto ipsec sa` output into VPN status + traffic-flow data |
| `bgp_manager.py` | Parses live BGP status output per VRF |
| `jumphost_connector.py` | SSH connectivity: direct, or through a jumphost |
| `host_keys.py` | SSH host-key checking for every connection (`accept-new` or `strict`) |
| `credentials.py` | Passwords in the system keychain; `python credentials.py status/migrate/set/delete` |
| `router_config_parser.py` | The non-GUI engine tying the above together (`RouterConfigParser`). Usable headlessly with no `tkinter` import at all. |
| `command_executor_addon.py` | Ad-hoc command execution tab |
| `multi_device_vrf_analysis_tab.py` | Multi-device VRF/VPN comparison tab |
| `tab_registry.py` / `settings.py` | The modular tab system (see below) |
| `settings_window.py` | The pre-flight Settings window (device inventory + tabs) |
| `ui.py` | The Tkinter front-end (`RouterConfigParserUI`) |
| `main.py` | Entry point -- runs Settings, then the main window (see below) |

`router_config_parser.py` has no GUI dependency, so the parsing engine can
be driven headlessly (see the snippet under [Usage](#headless-use)) --
handy for batch-processing a directory of config backups, or for tests.

### How a VRF's config is found

The slicing is done by `iosstd`, the engine of
[ios-config-standardizer](https://github.com/bobbyhathi/ios-config-standardizer),
so both tools agree on it and its tests cover both. A VRF's config is its
definition, its interfaces (by `vrf forwarding`), its BGP address-families
under their real `router bgp` header, its NAT rules and static routes, and
everything those name, followed outwards: route-maps, prefix-lists, ACLs,
NAT pools, the crypto chain, tracks and IP SLAs. IKEv2 policies go to every
VRF whose tunnels they would serve, so a policy in the global table is
shared. Lines are kept exactly as written, in the router's order.
`RouterConfigParser.shared_objects` lists what more than one VRF uses.

## Modular tabs & the Settings window

Only two tabs are core to the parse -> preview workflow and always shown:
**Log** and **Cisco IOS VRF Preview**. Everything else is optional,
live-device-oriented functionality that not every user wants open:

- VPN Status
- BGP Status
- VPN Traffic Flow
- VRF Summary
- Command Executor
- Multi-Device Analysis

Running `main.py` opens a **Settings window** first, where you choose which
of these to show and which `devices.json` inventory lists your routers and
jumphosts. Clicking **Launch** writes that choice to `settings.json` (local to your machine and not tracked
by git, since it can name real config backups; until the first Launch the
app starts from [`settings.json.example`](settings.json.example)) and opens the main
window already built with exactly those tabs -- there's no "restart to see
your tab change" step, because the main window doesn't exist yet when you
make the choice. Disabling a tab means its module isn't even imported --
e.g. if you leave Multi-Device Analysis off, `multi_device_vrf_analysis_tab.py`'s
dependencies are never loaded.

To reconfigure later, use **Settings > Change Settings... (restart)** in
the main window's menu bar -- it closes the main window and reopens
Settings, pre-filled with your current choices.

```json
{
  "enabled_tabs": ["vrf_summary", "command_executor"],
  "input_source": "file",
  "config_file": "devices.json",
  "input_file": "sample_configs/sample-edge-router-config.txt"
}
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate        # .venv\Scripts\activate on Windows
pip install -r requirements.txt
```

`requirements.txt` installs `iosstd` from GitHub. If you also work on
ios-config-standardizer in a folder next to this one, install that copy
instead, so changes to it show up here straight away:

```bash
pip install -e ../ios-config-standardizer
```

`tkinter` ships with the Python standard library on Windows/Linux. On
macOS with Homebrew Python you'll also need:

```bash
brew install python-tk@3.11   # match your python3's minor version
```

Copy the example device inventory and fill in real credentials (this file
is gitignored -- never commit it):

```bash
cp devices.json.example devices.json
```

### Passwords in the keychain

Passwords and enable secrets can live in the system keychain (macOS
Keychain, Windows Credential Manager, or Secret Service on Linux) instead
of in `devices.json`, where the value becomes the word `"keychain"`. To move
the ones already there:

```bash
python credentials.py status     # where each credential is kept (never shows values)
python credentials.py migrate    # moves plain-text ones to the keychain, rewrites devices.json
```

`migrate` stores and reads back every value before it changes the file, and
leaves the file alone if anything fails. Old copies of `devices.json`
(backups, other machines) still hold the passwords: delete them, and
consider changing the passwords. For a new device:

```bash
python credentials.py set device edge-router-01 password   # prompts
python credentials.py set device edge-router-01 secret
```

Passwords are read from the keychain only when connecting. Plain-text values
still work, but the app warns about them at start-up.

### SSH host keys

Every connection, to a jumphost or a device, checks the far end's SSH host
key, so a machine pretending to be your jumphost or router cannot take the
connection (and with it your passwords and the config). Set the policy in
`devices.json`:

```json
"ssh": {"host_key_policy": "accept-new", "known_hosts_file": ""}
```

- `accept-new` (default): the first connection to a host records its key
  and logs its fingerprint. After that, a different key is refused, with
  a message saying how to accept it if the change is expected.
- `strict`: hosts not already recorded are refused too.

Keys are read from `~/.ssh/known_hosts` and from the app's own `known_hosts`
file (in this folder, gitignored, unless `known_hosts_file` names another).
New keys are written to the app's file only. A device behind a jumphost is
recorded under its own address. Before this, the app accepted any key.

## Usage

```bash
python3 main.py
```

This opens the **Settings window**: pick the device inventory
(`devices.json`) and which optional tabs you want, then click **Launch**.

The main window's **Source** panel is where you choose what to read, and it
opens on the source you used last time:

- **Live device**: pick a device, then
  - **Connect** opens an SSH session (through its jumphost, with the
    host-key check) without fetching anything, so the Command Executor and
    the Refresh buttons can use it straight away. While connected the
    button reads **Disconnect**.
  - **Get Config** fetches the running config and VPN/BGP status over that
    session, connecting first if needed.
- **Config file**: **Browse...** loads the file as soon as you choose it
  (so does switching to a file already chosen, or pressing Enter in the
  box); **Reload** reads it again after it changes on disk.

The status line under the panels says which device is connected and where
the VRF list came from. From there, use **Cisco IOS Preview**, **Generate
Output**, or any enabled optional tab. **⚙ Settings...** (or **Settings >
Change Settings...**) takes you back to the Settings window.

### Headless use

```python
from router_config_parser import RouterConfigParser

rcp = RouterConfigParser(output_dir="vrf_outputs")
ok, vrf_names = rcp.parse_configuration("path/to/running-config.txt")
```

### Tests

```bash
python -m pytest
```

The tests use synthetic configs only, and need no device or network
access. The SSH tests start a small jumphost and Cisco-like SSH server on
127.0.0.1 (`tests/ssh_server.py`) and run the real connection code against
them; the keychain tests use an in-memory keyring, never your own.

## Sample data

`sample_configs/sample-edge-router-config.txt` is a **fully synthetic**
Cisco IOS config -- fictional hostnames and partner names, IPs drawn only
from the IANA/IETF documentation ranges (RFC 5737 / RFC 1918), and
obviously-fake pre-shared keys. It exercises the full parsing path: 3
VRFs, VTI tunnels, per-VRF BGP with route-map community tags (so both
Primary and Secondary site-role classification are demonstrated), NAT,
ACLs, IP SLA/tracking, and IKEv2/IPsec crypto.

`vrf_outputs/` is the **real, tool-generated output** from running the
parser against that sample config -- not hand-written -- so it's an
accurate preview of what the tool produces: a per-VRF Cisco IOS extract
under `deployed/all_vrf/<timestamp>/`, per-VRF JSON under `json/`, and the
global IKEv2/IPsec summary.

**Never** replace this sample with a real device config. A real running
config contains live pre-shared keys, password hashes and internal
addressing -- treat `devices.json` and any real config backups as secrets
and keep them out of version control (see `.gitignore`).

## License

MIT -- see [LICENSE](LICENSE).
