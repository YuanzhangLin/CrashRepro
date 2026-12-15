# Verification

- Status: `confirmed`
- Tested app: AgOpenWeb 26.6.55 official release APK
- Tested environment: Android 14 / API 34, x86_64 emulator
- APK SHA-256: `2B8D341B7672AEA50499E62E58C92FE1BE1B0D1B63C78EAFEAAAE99DAFDDBB11`

## Steps executed

1. Install the official APK and allow the first-run notification permission.
2. Explicitly launch `crc6411a7249d335632ad.MainActivity`.

## Result

AndroidRuntime twice reported `RemoteServiceException$CannotPostForegroundServiceNotificationException: Bad notification for startForeground`.
