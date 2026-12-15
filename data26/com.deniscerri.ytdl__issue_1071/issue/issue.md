# [Bug] Crash in FileUtil.moveFile() when backing up settings to a custom directory

- URL: https://github.com/deniscerri/ytdlnis/issues/1071
- Repo: deniscerri/ytdlnis
- Created: 2026-01-22T03:45:20Z
- State: closed

## Body

### ⠀

- [x] Tried latest version

### ⠀

- [x] This issue is not duplicated with any other open or closed issues

### Describe the bug

When backing up the application settings to a custom directory, the app crashes in `FileUtil.moveFile()` with `Invalid URI`. I did a small modification to:

https://github.com/deniscerri/ytdlnis/blob/abae9e8b2a83bca55292d31b890224e784e20553/app/src/main/java/com/deniscerri/ytdl/util/FileUtil.kt#L258

to have it print the stack trace, which gave me:

```
2026-01-21 22:40:06.837479 -0500 E/error   (14884): Invalid URI: /storage/emulated/0/TEST/YTDLnis/
2026-01-21 22:40:06.837479 -0500 E/error   (14884): java.lang.IllegalArgumentException: Invalid URI: /storage/emulated/0/TEST/YTDLnis/
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at android.provider.DocumentsContract.getTreeDocumentId(DocumentsContract.java:1360)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at androidx.documentfile.provider.DocumentFile.fromTreeUri(DocumentFile.java:136)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at com.deniscerri.ytdl.util.FileUtil$moveFile$2.invokeSuspend(FileUtil.kt:178)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at kotlin.coroutines.jvm.internal.BaseContinuationImpl.resumeWith(ContinuationImpl.kt:34)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:100)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at android.os.Handler.handleCallback(Handler.java:1070)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at android.os.Handler.dispatchMessage(Handler.java:125)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at android.os.Looper.dispatchMessage(Looper.java:333)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at android.os.Looper.loopOnce(Looper.java:263)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at android.os.Looper.loop(Looper.java:367)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at android.app.ActivityThread.main(ActivityThread.java:9287)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at java.lang.reflect.Method.invoke(Native Method)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at com.android.internal.os.RuntimeInit$MethodAndArgsCaller.run(RuntimeInit.java:566)
2026-01-21 22:40:06.837479 -0500 E/error   (14884):     at com.android.internal.os.ZygoteInit.main(ZygoteInit.java:929)
```

I think the issue is that `destDir` is expected to be a SAF tree URI here:

https://github.com/deniscerri/ytdlnis/blob/abae9e8b2a83bca55292d31b890224e784e20553/app/src/main/java/com/deniscerri/ytdl/util/FileUtil.kt#L178

but it is called with the output of `FileUtil.getBackupPath()`:

https://github.com/deniscerri/ytdlnis/blob/abae9e8b2a83bca55292d31b890224e784e20553/app/src/main/java/com/deniscerri/ytdl/database/viewmodel/SettingsViewModel.kt#L101

which always returns a local path due to `formatPath()`:

https://github.com/deniscerri/ytdlnis/blob/abae9e8b2a83bca55292d31b890224e784e20553/app/src/main/java/com/deniscerri/ytdl/util/FileUtil.kt#L310

### Expected behavior

The app should not crash

### Steps to reproduce

1. Set a custom backup directory (I used `/sdcard/TEST/YTDLnis`)
2. Start a backup

### Device information

Google Pixel 10 Pro XL running Android 16 QPR2

### Screenshots / Recordings

_No response_

### Additional context

_No response_

## Comments

### Comment by deniscerri (2026-01-24T21:42:44Z)

The core issue i would assume is that you lost permission on that folder and the app cant do anything about it.
Could happen if you fresh installed the app and then restored the backup. You restored the preference but the file permission on android need to happen through its folder picker.

So gain permission again within the app, should work as expected.

### Comment by chenxiaolong (2026-01-24T22:15:53Z)

This is happening with a fresh install of the app and then immediately changing the folder and taking a backup (without restoring a prior backup first).

### Comment by deniscerri (2026-01-24T22:46:13Z)

I am not able to reproduce, but regardless ill push a change so that the app uses the saf string instead of formatted path