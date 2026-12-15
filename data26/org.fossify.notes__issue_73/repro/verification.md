# Verification

- Status: `confirmed`
- Date: 2026-10-19
- Issue version under test: Fossify Notes 1.1.0, versionCode 3
- APK: `apk/notes-3-foss-release.apk`
- APK SHA-256: `5BDA57D71873C71342A3A27FBA2ECE296C7EBC864654112EE182444A2194AAB9`
- Source: https://github.com/FossifyOrg/Notes/releases/download/1.1.0/notes-3-foss-release.apk
- Tested environment: Android 14 / API 34, x86_64 emulator `GUIStudy_API34_Play` (`emulator-5554`)
- Matches issue: [FossifyOrg/Notes#73](https://github.com/FossifyOrg/Notes/issues/73), reported app version 1.1.0

## Steps executed

1. Place a 500,000-byte file with no newline at `/sdcard/Download/big.txt`.
2. Notes → overflow menu → Open file → `big.txt`.
3. Choose "Update the file itself at updating the note".
4. Keep Text note and confirm.
5. Start `org.fossify.notes/.activities.SettingsActivity`.

## Result on 1.1.0

Settings did not finish opening. The note activity stopped responding, then the process was killed.

- `ANR in Window{... org.fossify.notes/.activities.MainActivity}`
- Reason: `Input dispatching timed out (... Waited 5153ms for FocusEvent(hasFocus=false))`
- `ActivityManager: Process org.fossify.notes (pid 9495) has died: fg TOP`
- `Zygote: Process 9495 exited due to signal 9 (Killed)`

No `TransactionTooLargeException` and no `FATAL EXCEPTION` were captured in this run. An earlier attempt also died with signal 9 about 20 seconds after opening `big.txt`, before Settings was reached.

## Earlier 1.7.0 run

A previous verification used IzzyOnDroid 1.7.0 (versionCode 13, SHA-256 `5A56E0E39CC488E1F3B947D3801006D3B7450EC73C67F03195C64C5FD3B6BCED`) and recorded `TransactionTooLargeException` with a saved text field of 1000012 bytes. That signature is in `crash/stacktrace.txt`.
