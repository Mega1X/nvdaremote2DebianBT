# Debian hardware and VM test checklist

Keep `sudo journalctl -fu telepi-keyboard.service` open in a second SSH session during initial testing.

## Adapter ownership and preflight

- On VMware, confirm Bluetooth sharing is disabled.
- Confirm `lsusb` shows the physical USB adapter, not merely a VMware Bluetooth device.
- Confirm `bluetoothctl list` gives the intended adapter address.
- Confirm `diagnose.sh` reports the same configured address and BR/EDR support.
- Confirm service startup reports no PSM binding or SDP/profile error.

## Installation and recovery

- Confirm the service is active and TCP port 6837 is listening.
- Connect NVDA Remote, compare the certificate fingerprint, and hear the ready message.
- Leave NVDA Remote idle, interrupt its network connection, restore it, and confirm automatic reconnection without restarting TelePi.
- Toggle F11 ten times and confirm typing reaches only the selected side.
- Stop the service in remote mode and confirm Windows input recovers.
- On VMware, disconnect the USB adapter. Confirm the service exits/retries and no target key remains held.
- Return the adapter to the VM and confirm automatic service and target reconnection.
- Reboot both guest and Windows host and confirm VMware returns the adapter as expected.
- Hold a key from one controller, connect another client with the correct channel key, and confirm immediate takeover with a clean released-key state.
- Confirm an incorrect channel key cannot disconnect or replace the current controller.
- Press Left Ctrl+Left Alt+F10 and drop the NVDA Remote network before releasing the keys. Reconnect and confirm Left Ctrl+C reaches the target as a shortcut, not as a plain c.
- Set a channel key containing an accented character with `telepi-admin` and confirm NVDA Remote connects with it.

## SSH administration

- Run `sudo telepi-admin` and confirm every numbered menu item is spoken clearly by the SSH screen reader.
- Change a disposable command binding, test it, then restore the defaults through the menu.
- Give a paired device a spoken name and confirm status and connection announcements use it.
- Restart Bluetooth through the menu and confirm all bonds and custom names remain.
- Change the channel key, update NVDA Remote, and confirm reconnection with the new key only.
- Delete a disposable bond and confirm no other bond is removed.

## Pairing

- Pair Android using Left Ctrl+Left Alt+F12 and complete a spoken passkey with a Backspace correction.
- Repeat with iOS or iPadOS.
- Reboot Debian and confirm bonds remain.
- Test Escape cancellation and pairing timeout.
- Hold Left Ctrl+Left Alt+F11 beyond the keyboard repeat delay and confirm it only arms Forget; release and press F11 again to confirm.
- With the pairing window closed, try to pair a new phone. Confirm it fails and does not appear in `bluetoothctl devices Paired`.
- Open the window with Left Ctrl+Left Alt+F12 and confirm the same phone now pairs.
- With two paired targets and one selected and connected, make the other target connect. Confirm the selected target stays connected and still receives typing.
- Restart the service and reboot, confirming existing paired targets still reconnect.
- On a target paired with 0.2.12 or earlier, pair again as described in the README and confirm F13 to F24 reach it where the target supports them.
- Test AltGr+Enter and AltGr+Backspace and confirm they reach the target without running TelePi commands.
- After a command, release Ctrl and Alt before returning to ordinary typing.
- Pair a Windows host and verify Device Manager reports `Bluetooth HID Device` as working rather than `Status: Error`.
- If Windows was paired before 0.2.5, remove the bond from both Windows and Debian before retesting so Windows does not reuse its cached SDP record.

## Keyboard

- Press Left Ctrl+Left Alt+F9 and confirm NVDA announces the TelePi state. Restart the service and reboot Debian, confirming the state persists.
- With TelePi Num Lock on, change Windows and target Num Lock independently and confirm keypad 0 through 9 always type digits and Decimal types a period.
- With TelePi Num Lock off, confirm the keypad produces navigation, Insert, Delete, Home, End, and Page keys regardless of either host's Num Lock state.
- Confirm plain Num Lock is forwarded without changing the announced TelePi state, and confirm the F10 status command includes that state.
- Test letters, digits, punctuation, Enter, Numpad Enter, Tab, Backspace, navigation, Insert/Delete, and F1-F24.
- Test Shift, Ctrl, Alt, and Windows/Command shortcuts other than Ctrl+Alt+Delete.
- Test hold, repeat, release, and several simultaneous keys.
- Test volume, mute, play/pause, previous, and next if Windows exposes them.
- Test Caps Lock and Num Lock expectations; internal keyboard LED feedback is unavailable.
- With non-US layouts, use the same target layout and test every symbol key.

## Multiple targets and failures

- Press Left Ctrl+Left Alt+grave, browse every bonded target with Up and Down Arrow, press Enter, and confirm the announced target connects.
- Open the device menu and press Escape; confirm the current target remains unchanged. Repeat without pressing a key and confirm the menu times out after 20 seconds.
- While the device menu is open, press an ordinary letter and confirm it is not sent to the Bluetooth target.
- Pair two devices and test selection, spoken names, disconnect, connect, reboot reconnect, and confirmed forget.
- With one target selected, make a different bonded target request a connection and confirm TelePi rejects it without changing selection.
- Drop the NVDA Remote network while holding a modifier; no Bluetooth key may remain held.
- Disable target Bluetooth while holding a key; reconnect to a clean state.
- Leave each target idle until it disconnects, then confirm TelePi reconnects without toggling Bluetooth on the target.
- Restore a disposable VM snapshot and determine whether existing bonds still agree. Do not restore snapshots in normal paired operation.

For a report, save `diagnose.sh` output plus adapter make/model, USB vendor/product IDs, Debian release, BlueZ version, VMware version, target model, and target OS version.
