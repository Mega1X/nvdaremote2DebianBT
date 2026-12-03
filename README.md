# TelePi Keyboard for Debian

Version 0.2.13 allows new Bluetooth pairings only inside the pairing window, refuses connections from any device except the selected target, and fixes F13 to F24. Targets paired with an earlier version must pair again to use F13 to F24; see Upgrading to 0.2.13.

TelePi Keyboard turns either a physical Debian server or a Debian virtual machine into a Bluetooth Classic keyboard. The same package supports both environments. For a Raspberry Pi, use the separate [Raspberry Pi edition](https://github.com/Mega1X/NVDAremote2Rpibt) instead.

NVDA, through NVDA Remote, captures the Windows machine's internal keyboard and sends key events directly to Debian. Debian transmits them to a phone or tablet as Bluetooth HID. There is no NVDA Remote relay and no Windows keyboard driver.

`Windows internal keyboard -> NVDA Remote TLS connection -> Debian -> physical Bluetooth adapter -> mobile device`

**Tested:** version 0.2.13 in a Debian virtual machine under VMware Workstation with a separate USB Bluetooth adapter passed through to it. A virtual machine cannot use the host's built-in Bluetooth or VMware's Bluetooth sharing; see Requirements.

NVDA Remote's F11 control toggle switches between ordinary Windows/NVDA input and Bluetooth transmission. In remote mode NVDA Remote suppresses ordinary keys on Windows.

**NVDA Remote** in this document means any client that speaks the NVDA Remote protocol: the NVDA Remote add-on, the remote access feature built into NVDA, or TeleNVDA. All of them can control TelePi. The steps use F11, the default key in the NVDA Remote add-on and TeleNVDA for switching between controlling the local computer and the remote one; if your client uses a different key, as NVDA's built-in remote access may, use that key instead. Optional message encryption (`encryption_password`) is a TeleNVDA feature; leave it empty with the other clients.

## Features

- Direct NVDA Remote protocol-version-2 endpoint with shared channel key.
- NVDA Remote heartbeat, TCP keepalive, handshake timeout, and unconditional authenticated controller takeover with safe held-key release.
- TLS and optional AES-GCM message encryption, a TeleNVDA feature.
- Bluetooth Classic HID keyboard and consumer/media reports.
- Key-down/key-up state, modifiers, shortcuts, and six ordinary simultaneous keys.
- Spoken pairing, connection, target, and error messages through NVDA.
- A spoken bonded-device menu on Left Ctrl+Left Alt+grave, with Arrow navigation, Enter selection, Escape cancellation, and a 20-second timeout.
- Independent persistent TelePi Num Lock on Left Ctrl+Left Alt+F9, unaffected by Windows or the Bluetooth target's lock state.
- Stored Bluetooth bonds and multiple-target selection.
- New devices can pair only inside the two-minute pairing window. Pairing requests at other times are refused, and a bond that appears outside the window is removed and announced.
- The Bluetooth keyboard channels require an encrypted link from a paired device, so an unpaired device cannot connect.
- Outside pairing, only the selected target can connect. Any other device is refused before a single key is sent, and the selected target stays connected.
- When an NVDA Remote controller disconnects or is replaced, TelePi also forgets which command keys were held, so a key held at that moment cannot swallow a later key press.
- A Bluetooth host that unplugs the virtual cable forgets only its own bond.
- NVDA Remote channel keys may contain accented and other non-ASCII characters.
- Bounded 2-to-30-second Bluetooth reconnect backoff, immediate reconnect on real key activity, and release-all protection after network, Bluetooth, or USB-adapter loss.
- HID Get/Set Protocol, Get/Set Idle, Get/Set Report, Suspend, Exit Suspend, and Virtual Cable Unplug handling.
- Correct HID SDP identifiers and value types through attribute `0x0210`, including Remote Wake, for strict Windows-host compatibility.
- Persistent Bluetooth-adapter selection by address rather than unstable `hci0` numbering.
- Preflight rejection of BLE-only adapters, unavailable HID sockets, multiple ambiguous adapters, and detected VMware shared virtual radios.
- Debian installer, systemd service, accessible configuration, diagnostics, tests, and uninstaller.

Ctrl+Alt+Delete is not supported because Windows captures it. Laptop firmware keys such as some Fn combinations may also be invisible to NVDA. Ordinary Ctrl, Alt, Shift, Windows/Command, navigation, function, and mapped media-key combinations are supported.

## Requirements

- A current Debian or Debian-family installation using systemd.
- Root access for installation and raw Bluetooth HID sockets.
- A Bluetooth controller supported by Linux and BlueZ.
- Bluetooth Classic BR/EDR support. A BLE-only controller is unsuitable for this implementation.
- Network reachability from the Windows NVDA Remote computer to TCP port 6837 on Debian.
- NVDA on Windows, with the NVDA Remote add-on, NVDA's built-in remote access, or TeleNVDA.
- An Android, iOS, or other target accepting Bluetooth Classic keyboards.

On a dedicated physical server, an internal or USB adapter can be used.

**In a virtual machine, a separate USB Bluetooth adapter passed through to the guest as a USB device is required.** The host computer's built-in Bluetooth, such as a laptop's internal adapter, cannot be used, and neither can VMware's Bluetooth sharing. See VMware Workstation setup.

The installer disables BlueZ's built-in `input` plugin globally. This prevents it from claiming the HID service being implemented by TelePi. The Debian system should therefore be dedicated to this transmitter role; it will no longer act as a host for an ordinary Bluetooth keyboard until TelePi is uninstalled.

## VMware Workstation setup

You need a separate USB Bluetooth Classic adapter, passed through to the virtual machine as a USB device. Two things that look like alternatives do not work:

- **VMware Bluetooth sharing.** The **Share Bluetooth devices with the virtual machine** option gives the guest a VMware-controlled virtual radio, which cannot advertise the guest as a discoverable keyboard. Leave it off. TelePi's preflight detects this virtual radio and refuses to start.
- **The host's built-in Bluetooth.** A laptop's or desktop's internal Bluetooth cannot be used. It is usually part of a combined Wi-Fi and Bluetooth card, and capturing it can disrupt the host's Wi-Fi and other functions.

1. Create a small Debian server VM. One virtual CPU and 512 MB to 1 GB RAM are sufficient.
2. Give it bridged networking, or configure a NAT forward for TCP port 6837.
3. In VM settings, ensure a USB controller is present. USB 2.0 is sufficient for Bluetooth; USB 3 also normally works.
4. Disable VMware Bluetooth sharing.
5. Connect a separate USB Bluetooth Classic adapter to the Windows host.
6. With the VM running, use `VM > Removable Devices > adapter name > Connect (Disconnect from Host)`.
7. In Debian, `lsusb` must show the physical adapter and `bluetoothctl list` must show a controller.
8. Configure VMware to reconnect that USB device to this VM at startup if the installed Workstation version provides that choice.

The passed adapter becomes unavailable to Windows while the guest owns it. Windows keeps using its own built-in Bluetooth, if it has one, for its other devices. The dedicated USB adapter also gives the guest a stable hardware identity.

Avoid taking or restoring VM snapshots while a phone is connected. Restoring an old BlueZ bond database can make the phone and server disagree about pairing keys. The physical adapter's Bluetooth address and `/var/lib/bluetooth` should remain together.

## Physical Debian setup

Connect or enable the Bluetooth adapter before installation. With one adapter, `adapter_address = auto` is sufficient. With several, select the intended device by the address printed by `bluetoothctl list`. The configured address remains stable even if Linux later changes its `hci` number.

If this is a desktop Debian installation, understand that disabling BlueZ's input plugin affects every local adapter. A dedicated server or VM is preferable when the computer must still receive input from Bluetooth keyboards.

## Installation

On Debian, clone this repository and enter it:

```text
sudo apt install git
git clone https://github.com/Mega1X/nvdaremote2DebianBT.git
cd nvdaremote2DebianBT
```

Alternatively, copy this complete folder to Debian and enter it. Then run:

```text
sudo bash install.sh
```

Use the same command to upgrade an existing installation. Configuration, TLS credentials, selected targets, and BlueZ bonds are retained. The installer stops the existing service before testing the raw HID sockets and starts the updated service after preflight.

The installer:

1. Confirms a Debian-family system and systemd.
2. Checks for BlueZ, D-Bus Python bindings, cryptography, and diagnostic utilities, downloading only packages that are missing.
3. Generates a random NVDA Remote channel key and self-signed TLS certificate on first installation.
4. Disables BlueZ's conflicting input plugin.
5. Selects the configured adapter and checks BR/EDR support.
6. Detects a recognizable VMware shared virtual Bluetooth controller.
7. Probes raw Classic HID L2CAP PSMs 0x11 and 0x13.
8. Enables and starts the systemd service only after preflight succeeds.

Save the printed server address, channel key, and TLS SHA-256 fingerprint.

If several adapters exist, initial preflight intentionally fails instead of guessing. Run:

```text
sudo /opt/telepi-keyboard/configure.sh
```

Enter the selected adapter's Bluetooth address, then rerun `sudo bash install.sh`. The same configuration tool changes the channel key, optional encryption password, and advertised keyboard name.

## Connect NVDA Remote

In NVDA Remote's connect dialog, choose Client and Control another machine. Enter the Debian server address, port 6837, and the channel key printed by the installer. If an encryption password was configured, enter the same one; only TeleNVDA supports this.

On first connection, compare NVDA Remote's TLS certificate fingerprint with the installer output before trusting it. After the spoken ready message, F11 enters remote mode; F11 again returns to normal Windows input.

Release all keys before pressing F11. NVDA Remote sends key events but no explicit mode-change message, so Debian cannot identify a key physically held across the transition until another safety event clears the report.

## Pair a target

1. Connect NVDA Remote and press F11 for remote mode.
2. Press Left Ctrl+Left Alt+F12. TelePi disconnects the current target, then keeps pairing and discoverability open for two minutes.
3. Select `NVDA Bluetooth Keyboard` in the phone's Bluetooth settings.
4. When the phone displays a passkey, Debian speaks the request through NVDA. Type the digits and press Enter. Backspace corrects a digit and Escape cancels.
5. The completed bond is stored by BlueZ and the target becomes selected.

Passkey digits are consumed locally rather than sent as typing.

New devices can pair only while this two-minute window is open. At all other times TelePi refuses pairing requests; if a pairing appears anyway, it is removed and NVDA announces that it was rejected. The keyboard channels also require an encrypted link from a paired device, so an unpaired device cannot connect at all. The `max_bonds` limit is checked when each pairing completes.

Outside pairing, only the selected target receives typing. If another paired device tries to connect, TelePi refuses it before any key is sent and the selected target stays connected. When no target is selected, only an already-paired device is accepted.

### Repairing a Windows pairing created before 0.2.5

Windows caches the Bluetooth SDP record during pairing. If Windows paired with TelePi Debian 0.2.2 or earlier, upgrading alone cannot replace the cached invalid HID record.

1. Install Debian edition 0.2.5.
2. In Windows Bluetooth settings, remove `NVDA Bluetooth Keyboard`.
3. Select that Windows target in TelePi and press Left Ctrl+Left Alt+F11 twice, or run `sudo bluetoothctl remove WINDOWS-BLUETOOTH-ADDRESS`. Do not remove another target's address.
4. Press Left Ctrl+Left Alt+F12 and pair from Windows again. Device Manager should create a working `Bluetooth HID Device` rather than one with an error status.

### Upgrading to 0.2.13

Earlier versions described a keyboard key range that stopped below F13, so Bluetooth hosts ignored F13 to F24. Hosts save this description when they pair, so a target paired with 0.2.12 or earlier keeps the old range. To use F13 to F24 on such a target, remove `NVDA Bluetooth Keyboard` from the target's Bluetooth settings, forget the target in TelePi with Left Ctrl+Left Alt+F11 twice, then pair again with Left Ctrl+Left Alt+F12. All other keys work without pairing again, and existing bonds are kept by the upgrade.

## Remote commands

| Command | Action |
|---|---|
| Left Ctrl+Left Alt+F12 | Open pairing for two minutes |
| Left Ctrl+Left Alt+grave | Open the spoken bonded-device selection menu |
| Left Ctrl+Left Alt+F9 | Toggle TelePi Num Lock and speak its new state |
| Left Ctrl+Left Alt+Page Up | Switch to previous bonded target |
| Left Ctrl+Left Alt+Page Down | Switch to next bonded target |
| Left Ctrl+Left Alt+Enter | Retry connection to selected target |
| Left Ctrl+Left Alt+Backspace | Disconnect current target |
| Left Ctrl+Left Alt+F10 | Speak status and selected target |
| Left Ctrl+Left Alt+F11 twice | Forget selected target and bond |

Commands require the left Ctrl and left Alt keys. AltGr, Right Alt, and right-side Ctrl/Alt combinations are transmitted normally. The exact left-side command chords are reserved and cannot be sent to the target. Commands are edge-triggered, so holding a key cannot repeat a command or confirm Forget. Release Ctrl and Alt after a command before ordinary typing; TelePi intentionally releases remote HID state when executing a command. Previous and Next connect only the selected target. Forget requires a separate second F11 press within five seconds.

In the spoken device menu, Up and Down Arrow wrap through the bonded targets and announce their custom spoken names. Enter selects and connects to the announced target; Escape cancels. All other keys are consumed while the menu is active, and the menu automatically cancels after 20 seconds. The existing Page Up and Page Down commands remain available.

TelePi Num Lock defaults to off on a new installation and is saved across service restarts and reboots. When on, physical keypad digits are sent as ordinary number-row digits and keypad Decimal as an ordinary period, so neither host's Num Lock can reinterpret them. When off, keypad 0 through 4 and 6 through 9 become Insert, End, Down, Page Down, Left, Right, Home, Up, and Page Up; Decimal becomes Delete, while keypad 5 has no portable navigation action. Keypad operators and Enter retain their normal meanings. Plain Num Lock is still sent to the Bluetooth target and does not change TelePi's state. The F10 status command includes TelePi Num Lock state.

## SSH administration

Log in with SSH and run:

```text
sudo telepi-admin
```

The numbered, screen-reader-friendly menu can change the NVDA Remote channel key, list or delete paired bonds, restart BlueZ and TelePi without deleting other bonds, change every command combination, and set a local spoken name for each paired Bluetooth address. Changing the channel key or command bindings restarts TelePi. Deleting a bond requires typing `DELETE`; restarting Bluetooth requires typing `RESTART`.

Command combinations use plus-separated names such as `alt+windows+enter` or `left_ctrl+left_alt+f12`. At least one modifier is required, duplicate combinations are rejected, and the previous configuration is restored automatically if TelePi cannot restart. Device names are stored locally and affect TelePi speech only; they do not rename the phone itself.

There is intentionally no NVDA Remote administration interface. Keep SSH available as the recovery method. Changing the channel key requires updating NVDA Remote before reconnecting.

## Adapter removal and recovery

If a VMware USB adapter is disconnected, TelePi releases its current HID state and exits. The systemd service retries automatically. When VMware returns the same adapter to Debian, the service selects it by address, restarts, and attempts to reconnect to the saved target.

The adapter must retain the same address. Replacing it with a different unit requires changing `adapter_address` and pairing the phone again.

VMware can leave the device assigned to Windows after a host reboot. If diagnostics report no adapter, reconnect it using VMware's Removable Devices menu.

## Diagnostics

Run:

```text
sudo /opt/telepi-keyboard/diagnose.sh
```

The report includes Debian and virtualization details, USB devices, Bluetooth controllers and capabilities, full paired-device state, active Bluetooth connections, radio blocks, NVDA Remote TCP sessions, service and BlueZ logs, adapter preflight, and TLS fingerprint. It omits the channel key and encryption password.

Latency messages measure time from a key message entering TelePi to the HID report being accepted by the Linux Bluetooth socket. They do not include time before NVDA Remote sends the message or radio time after the Linux kernel accepts it. A high `processing` value points to server work; a high `sender_queue` value points to Bluetooth/socket backpressure. Low TelePi values with perceptible delay point toward NVDA Remote, the VM network, USB passthrough, or over-air Bluetooth.

Useful commands:

```text
sudo journalctl -fu telepi-keyboard.service
sudo systemctl restart telepi-keyboard.service
sudo PYTHONPATH=/opt/telepi-keyboard/src python3 -m telepi_keyboard.preflight
```

To restart both Bluetooth and TelePi without deleting bonds or configuration:

```text
sudo systemctl stop telepi-keyboard.service
sudo systemctl restart bluetooth.service
sudo systemctl start telepi-keyboard.service
```

BlueZ bonds in `/var/lib/bluetooth` and TelePi configuration in `/etc/telepi-keyboard` are preserved.

Run `sudo bash uninstall.sh` from this package to remove the service and restore BlueZ's input plugin. Configuration and Bluetooth bonds are preserved deliberately.

## Security

TLS protects the network connection. The channel key controls admission; optional AES-GCM, a TeleNVDA feature, additionally encrypts NVDA Remote messages. Use a strong unique key, compare the first-use certificate fingerprint, and allow port 6837 only on a trusted LAN. Do not expose it directly to the Internet.

A VM NAT rule should forward only TCP 6837 to this guest. Bridged networking needs an equivalent host or network firewall rule.

## Verification status and limitations

Run `bash run-tests.sh` for the automated suite. It covers NVDA Remote liveness and oversized input; edge-triggered AltGr-safe controls; extended key mapping and deterministic media state; HID control and reconnect backoff; selected-target enforcement before any report is sent; pairing-window and bond-admission rules; controller-loss key-state reset; virtual-cable unplug handling; passkey entry; strict SDP structure; persistent adapter selection; and VMware virtual-radio identification.

Version 0.2.13 has been tested end to end on real hardware: in a Debian virtual machine under VMware Workstation, with a USB Bluetooth adapter passed through to the guest, sending keystrokes from NVDA Remote to paired Bluetooth targets. The separate [Raspberry Pi edition](https://github.com/Mega1X/NVDAremote2Rpibt) of the same version has also been tested on a Raspberry Pi 3B+.

Adapter firmware, BlueZ versions, and VMware USB passthrough behavior vary between systems. On a different adapter, Debian release, or host, work through `docs/HARDWARE-TEST-CHECKLIST.md` before relying on it.

Keyboard mapping follows Windows virtual-key semantics and a standard US-position HID layout. For other layouts, configure the same layout on the phone and test every symbol key. Internal-keyboard lock LEDs are not controlled by the remote phone.

MIT licensed.
