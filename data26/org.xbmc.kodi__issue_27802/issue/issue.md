# Kodi issue #27802

- Issue: https://github.com/xbmc/xbmc/issues/27802
- Title: `[file manager] Installing 0 byte zip script crashes to desktop`
- Issue status: closed; labels include Resolution: Fixed and Triage: Confirmed

Reproduced on Android 14 with Kodi 21.3 by installing a zero-byte ZIP. The crash is `SIGSEGV` in `org.xbmc.kodi`.
