# Java exception on cards with a leading dollar sign `$` in the answer.

- URL: https://github.com/ankidroid/Anki-Android/issues/20575
- Repo: ankidroid/Anki-Android
- Created: 2026-03-24T19:35:21Z
- State: closed

## Body

### Checked for duplicates?

- [x] This issue is not a duplicate

### Does it also happen in the desktop version?

- [x] This bug does not occur in the latest version of Anki Desktop

### What are the steps to reproduce this bug?

1. On any note type, begin the answer with a dollar sign. For instance:  
Q: `List directory contents.`  
A: `$ ls`  

2. Study the forward-to-back card of the note.
3. Press the `Show answer` button.

What happens:  
`java.lang.IllegalArgumentException: Illegal group reference`

What I expect to happen:
Properly show the answer. Anki desktop (Kubuntu) does properly show the answer, for instance.

### Expected behaviour

Properly show the answer. Anki desktop (Kubuntu) does properly show the answer, for instance.

### Debug info

```text
AnkiDroid Version = 2.24.0alpha10 (00d60d12413e19be766565cd711d1a7408413876)  
Backend Version = 0.1.63-anki25.09.2 (25.09.2 3890e12c9e48c028c3f12aa58cb64bd9f8895e30)  
Android Version = 16 (SDK 36)  
ProductFlavor = full  
Device Info = samsung | samsung | e3q | e3qxxx | SM-S928B | qcom  
WebView Info = [com.google.android.webview | 763215903]: Mozilla/5.0 (Linux; Android 16; SM-S928B Build/BP2A.250605.031.A3; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/145.0.7632.159 Mobile Safari/537.36  
ACRA UUID = dbd8ca2f-d931-4ea7-9b11-10f3600f9009  
FSRS = 5.1.0 (Enabled: false)  
Crash Reports Enabled = true
```

### (Optional) Anything else you want to share?

_No response_

### Research

- [x] I have checked the [manual](https://ankidroid.org/docs/manual.html) and the [FAQ](https://github.com/ankidroid/Anki-Android/wiki/FAQ) and could not find a solution to my issue
- [x] (Optional) I have confirmed the issue is not resolved in the latest alpha release ([instructions](https://docs.ankidroid.org/manual.html#betaTesting))

## Comments

### Comment by david-allison (2026-03-24T19:40:42Z)

Hi @dotancohen, long time no see!

### Comment by david-allison (2026-03-24T19:52:03Z)

I can't replicate this yet (API 33 phone, API 36 tablet). 

* Is this using the old or the new study screen?
* Is it possible for you to attach an exported card, or provide the card template as markdown?

### Comment by david-allison (2026-03-24T21:57:04Z)

Reproduced:

* New Study Screen with 'Type answers into card'

```
21:56:16.513 CardViewerViewModel      V  showAnswer()
21:56:16.518 ReviewerViewModel        V  ReviewerViewModel::typeAnsFilter
21:56:16.526 CoroutineH...chCatching  W  java.lang.IllegalArgumentException: Illegal group reference (Fix with AI)
                                         	at java.util.regex.Matcher.appendExpandedReplacement(Matcher.java:1120)
                                         	at java.util.regex.Matcher.appendReplacementInternal(Matcher.java:888)
                                         	at java.util.regex.Matcher.appendReplacement(Matcher.java:1040)
                                         	at java.util.regex.Matcher.replaceAll(Matcher.java:1242)
                                         	at kotlin.text.Regex.replace(Regex.kt:180)
                                         	at com.ichi2.anki.previewer.TypeAnswer.answerFilter(TypeAnswer.kt:58)
                                         	at com.ichi2.anki.previewer.TypeAnswer$answerFilter$1.invokeSuspend(Unknown Source:21)
                                         	at kotlin.coroutines.jvm.internal.BaseContinuationImpl.resumeWith(ContinuationImpl.kt:34)
                                         	at kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:101)
                                         	at kotlinx.coroutines.internal.LimitedDispatcher$Worker.run(LimitedDispatcher.kt:113)
                                         	at kotlinx.coroutines.scheduling.TaskImpl.run(Tasks.kt:89)
                                         	at kotlinx.coroutines.scheduling.CoroutineScheduler.runSafely(CoroutineScheduler.kt:589)
                                         	at kotlinx.coroutines.scheduling.CoroutineScheduler$Worker.executeTask(CoroutineScheduler.kt:823)
                                         	at kotlinx.coroutines.scheduling.CoroutineScheduler$Worker.runWorker(CoroutineScheduler.kt:720)
                                         	at kotlinx.coroutines.scheduling.CoroutineScheduler$Worker.run(CoroutineScheduler.kt:707)
```