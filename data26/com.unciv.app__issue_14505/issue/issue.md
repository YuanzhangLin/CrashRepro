#  4.19.8 - Crash when changing the multiplayer string - SOLVED 4.19.9

- URL: https://github.com/yairm210/Unciv/issues/14505
- Repo: yairm210/Unciv
- Created: 2026-01-22T03:48:23Z
- State: closed

## Body

### Is there an existing issue for this?

- [x] I have searched the existing issues

### Game Version

4.19.8

### Describe the bug

Attempting to edit the server address field in 4.19.8 on android or windows crashes the game with this error:

**Platform:** Android
**Version:** 4.19.8 (Build 1196)
**Rulesets:** [Civ V - Vanilla, Civ V - Gods & Kings]
**Last Screen:** `com.unciv.ui.screens.mainmenuscreen.MainMenuScreen`

--------------------------------

Device Model: motorola edge 2024
API Level: 35
System Memory: 7463 MB
    Available (used by Kernel): 2661 MB
    System Low Memory state: false
    Java heap limit: 512 MB
    Java heap free: 9 MB

--------------------------------


**Message:**
```
java.lang.RuntimeException: Actor: UncivTextField
	at com.badlogic.gdx.scenes.scene2d.Actor.notify(Actor.java:197)
	at com.badlogic.gdx.scenes.scene2d.Actor.fire(Actor.java:157)
	at com.badlogic.gdx.scenes.scene2d.Stage.keyTyped(Stage.java:451)
	at com.unciv.ui.screens.basescreen.UncivStage.keyTyped$lambda$0(UncivStage.kt:113)
	at com.unciv.ui.screens.basescreen.UncivStage.$r8$lambda$ccxzIEG7yNMljG8MeKLG7lOdruY(Unknown Source:0)
	at com.unciv.ui.screens.basescreen.UncivStage$$ExternalSyntheticLambda1.invoke(D8$$SyntheticClass:0)
	at com.unciv.ui.crashhandling.CrashHandlingExtensionsKt.wrapCrashHandling$lambda$0(CrashHandlingExtensions.kt:17)
	at com.unciv.ui.crashhandling.CrashHandlingExtensionsKt.$r8$lambda$ZmD3ejHdHQgJjNvghy9393ssfKE(Unknown Source:0)
	at com.unciv.ui.crashhandling.CrashHandlingExtensionsKt$$ExternalSyntheticLambda0.invoke(D8$$SyntheticClass:0)
	at com.unciv.ui.screens.basescreen.UncivStage.keyTyped(UncivStage.kt:113)
	at com.badlogic.gdx.backends.android.DefaultAndroidInput.processEvents(DefaultAndroidInput.java:429)
	at com.badlogic.gdx.backends.android.AndroidGraphics.onDrawFrame(AndroidGraphics.java:501)
	at android.opengl.GLSurfaceView$GLThread.guardedRun(GLSurfaceView.java:1573)
	at android.opengl.GLSurfaceView$GLThread.run(GLSurfaceView.java:1272)
Caused by: java.lang.RuntimeException: Actor: UncivTextField
	at com.badlogic.gdx.scenes.scene2d.Actor.notify(Actor.java:197)
	at com.badlogic.gdx.scenes.scene2d.Actor.fire(Actor.java:157)
	at com.badlogic.gdx.scenes.scene2d.ui.TextField.changeText(TextField.java:647)
	at com.badlogic.gdx.scenes.scene2d.ui.TextField$TextFieldClickListener.keyTyped(TextField.java:1087)
	at com.badlogic.gdx.scenes.scene2d.InputListener.handle(InputListener.java:57)
	at com.badlogic.gdx.scenes.scene2d.Actor.notify(Actor.java:193)
	... 13 more
Caused by: kotlin.UninitializedPropertyAccessException: lateinit property selectBox has not been initialized
	at com.unciv.ui.popups.options.MultiplayerSelectBoxHelpers$RefreshSelectOptions.getSelectBox(MultiplayerSelectBoxHelpers.kt:63)
	at com.unciv.ui.popups.options.MultiplayerSelectBoxHelpers$RefreshSelectOptions.update(MultiplayerSelectBoxHelpers.kt:77)
	at com.unciv.ui.popups.options.MultiplayerTab.addMultiplayerServerOptions$lambda$2(MultiplayerTab.kt:129)
	at com.unciv.ui.popups.options.MultiplayerTab.$r8$lambda$nR8hZZvfbzfKTQLfR-IPsLE0rGU(Unknown Source:0)
	at com.unciv.ui.popups.options.MultiplayerTab$$ExternalSyntheticLambda10.invoke(D8$$SyntheticClass:0)
	at com.unciv.ui.components.input.OnChangeListener.changed(ActivationExtensions.kt:131)
	at com.badlogic.gdx.scenes.scene2d.utils.ChangeListener.handle(ChangeListener.java:28)
	at com.badlogic.gdx.scenes.scene2d.Actor.notify(Actor.java:193)
	... 18 more

```

### Steps to Reproduce

1. Go to multiplayer in options
2. Click on server address field
3. Type in anything
4. See error


### Screenshots

_No response_

### Link to save file

_No response_

### Operating System

Android

### Additional Information

_No response_

## Comments

### Comment by LeadProphet (2026-01-22T04:01:58Z)

not that it's worth much, but MS copilot seemed to think it knew exactly what was going on based on the stack trace:

What the error really says
Caused by: kotlin.UninitializedPropertyAccessException:
lateinit property selectBox has not been initialized
    at MultiplayerSelectBoxHelpers$RefreshSelectOptions.getSelectBox(...:63)
    at MultiplayerSelectBoxHelpers$RefreshSelectOptions.update(...:77)
    at MultiplayerTab.addMultiplayerServerOptions$lambda$2(MultiplayerTab.kt:129)
    at OnChangeListener.changed(ActivationExtensions.kt:131)


A ChangeListener attached to a UncivTextField (or something it triggers) is calling RefreshSelectOptions.update().
Inside that method (or its getter), you access a lateinit var selectBox before it has been initialized.
libGDX wraps the exception during event dispatch as RuntimeException: Actor: UncivTextField, which is why the top of the stack mentions the text field and keyTyped.

So the crash is not a low-level libGDX issue; it’s an initialization order bug in your Unciv UI code: the update routine runs too early relative to when selectBox is set up.
Why it happens (event flow)

User types in the text field → TextField.changeText fires a ChangeEvent.
Your ChangeListener (via addMultiplayerServerOptions$lambda$2) reacts and calls RefreshSelectOptions.update().
update() (or getSelectBox()) touches selectBox, which is declared lateinit but hasn’t been assigned yet.
Kotlin throws UninitializedPropertyAccessException.

How to fix it (pick one or combine)
1) Initialize before use (best if feasible)
Make sure selectBox is assigned before you attach the listener or before any calls to update() can occur.
Plain Textclass RefreshSelectOptions {    lateinit var selectBox: SelectBox<String>    // ...}// In setup code:val refresh = RefreshSelectOptions()refresh.selectBox = createSelectBox(...)      // assign firsttextField.addListener(changeListener { /* may call refresh.update() */ })Show more lines
Or, if the ChangeListener is created in addMultiplayerServerOptions, reorder so the selectBox is created and assigned before the listener is added.
2) Defer with lazy instead of lateinit
If creation is guaranteed and deterministic, but should be deferred until first use:
Kotlinval selectBox: SelectBox<String> by lazy { createSelectBox() }Show more lines
This avoids uninitialized access as long as createSelectBox() can safely run at first use.
3) Make it nullable and guard access
If there’s a valid time window where the select box isn’t available yet, reflect that in the type:
Kotlinprivate var selectBox: SelectBox<String>? = nullfun update() {    val sb = selectBox ?: return // or log/queue until ready    // use sb...}Show more lines
4) Guard lateinit with isInitialized
If you must keep lateinit:
Kotlinlateinit var selectBox: SelectBox<String>fun update() {    if (!this::selectBox.isInitialized) {        // Either return early, or initialize, or schedule update after init        return    }    // use selectBox...}Show more lines
5) Control when updates can run
If the listener can fire during construction:

Attach the listener only after UI composition is complete.
Or temporarily suppress change events during setup:

Kotlinvar buildingUI = true// building...buildingUI = falsetextField.addListener(object : ChangeListener() {    override fun changed(event: ChangeEvent, actor: Actor) {        if (buildingUI) return        refresh.update()    }})``Show more lines
6) Avoid heavy side-effects in keyTyped
If update() refreshes options that depend on other components, consider moving that logic to a safer point (e.g., on focus lost, explicit “Apply”, or after a short debounce), so it won’t race with UI creation:
Kotlin// Debounce exampleval timer = Timer()textField.setTextFieldListener { _, _ ->    timer.clear()    timer.scheduleTask(object : Timer.Task() {        override fun run() = Gdx.app.postRunnable { refresh.update() }    }, 0.15f)}Show more lines
Where to look in your code (per stack)

MultiplayerSelectBoxHelpers.kt:63 → the getSelectBox() that throws. Ensure selectBox is initialized by the time this runs, or guard as above.
MultiplayerSelectBoxHelpers.kt:77 → update() references selectBox. Add guards or reorder init.
MultiplayerTab.kt:129 → the lambda that reacts to changes. Check if it can fire during tab construction. Move listener hookup after all components are created and assigned.

A quick safety pattern
Plain Textclass RefreshSelectOptions(    private val buildSelectBox: () -> SelectBox<String>) {    // Use lazy if creation is deterministic and side-effect free    private val selectBox by lazy { buildSelectBox() }    fun updateSafely() {        // If you stick to lazy, you can skip guards        val sb = selectBox        // ... update logic using sb    }}// Wiring:val refresh = RefreshSelectOptions { createYourSelectBox() }textField.addListener(object : ChangeListener() {    override fun changed(event: ChangeEvent, actor: Actor) {        refresh.updateSafely()    }})Show more lines
Or, if you need to avoid creation until the UI is fully mounted:
Kotlinlateinit var selectBox: SelectBox<String>var uiReady = falsefun buildUI() {    selectBox = createSelectBox()    uiReady = true}fun update() {    if (!uiReady || !this::selectBox.isInitialized) return    // use selectBox}Show more lines

If you can share the snippet around MultiplayerSelectBoxHelpers.RefreshSelectOptions (lines ~55–85) and how addMultiplayerServerOptions wires the listener at line 129, I can suggest the minimal, safe reorder/guard that matches your current architecture. Given the flow, the smallest fix is usually attach the ChangeListener after selectBox has been created/assigned, plus a one-line guard inside update() to be extra safe.

### Comment by yairm210 (2026-01-22T08:43:49Z)

Already solved by 1164416accf81cdc1416647404495bd09a193b36, releasing a version now

### Comment by RowanHawkins (2026-02-11T13:24:00Z)

> not that it's worth much, but MS copilot seemed to think it knew exactly what was going on based on the stack trace:

It was a divisor error. Microsloth has admitted after their last several patch fiascos that ai coding for bug fixes is a mistake.