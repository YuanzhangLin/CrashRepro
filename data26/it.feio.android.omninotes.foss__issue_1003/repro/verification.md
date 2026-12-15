# Verification

- Status: `confirmed`
- Date: 2026-10-19
- Tested app: Omni Notes 6.3.1, F-Droid build 331 (`it.feio.android.omninotes.foss`)
- APK: `apk/it.feio.android.omninotes.foss_331.apk`
- APK SHA-256: `B39CE6942F208194AD47E40830C6D3F4EF8FEA8F3F57A16F3CD72D98A9F0D5FD`
- Tested environment: Android 14 / API 34, x86_64 emulator `GUIStudy_API34_Play` (`emulator-5554`)
- Matches issue: [federicoiosue/Omni-Notes#1003](https://github.com/federicoiosue/Omni-Notes/issues/1003)

## Steps executed

1. Launch Omni Notes 6.3.1 and dismiss the changelog.
2. Create a text note.
3. Grant location permission (`ACCESS_FINE_LOCATION` and `ACCESS_COARSE_LOCATION` were already granted before the tap).
4. Open Attachment and choose Location.

## Result

The process crashed immediately. Logcat `AndroidRuntime` reported:

`java.lang.UnsupportedOperationException: This is just an usless class to make compiler happy!`

The application frames match the issue: `LocationGooglePlayServicesWithFallbackProvider.<init>` → `GeocodeProviderBaseFactory.getProvider` → `GeocodeHelper.getLocation` → `DetailFragment.getLocation` → `DetailFragment.displayLocationDialog`.

Full stack: `crash/stacktrace.txt`.

## Still missing

- Screen recording.
- Checked-out source commit for build 331.
