# Verification

- Status: `confirmed`
- Tested app: Kodi 21.3, version code 2103001
- Tested environment: Android 14 / API 34, x86_64 emulator
- APK SHA-256: `2CED80C56809F73A21726CEFC406233CC143566333CEA6882AF67576A0852407`

## Steps executed

1. Complete Kodi storage-permission setup.
2. Open Add-ons.
3. Open Add-on browser.
4. Choose Install from zip file.
5. Choose External storage.
6. Open Download.
7. Select a locally created zero-byte ZIP.

## Result

Kodi crashed. Logcat reported a ZIP-directory error followed by `SIGSEGV` and a null-pointer dereference (`fault addr 0x8`) in `org.xbmc.kodi`.
