# 主線與子任務共用：地圖重名時強制結合截圖消歧（插入 COMMON_PROTOCOL；executor 單獨拼接）
SAME_LABEL_VISION_PROTOCOL = """
【同名標籤與視覺判斷（截圖優先）】：
若 UI 地圖中出現**兩行或以上**列表項的**標籤文字相同**（即「- 某某:」中冒號前的可讀名一致，如多個「Add」），僅憑文字無法區分時：**必須**結合**當前截圖**，對照各行 `pos` 與 `size` 在畫面上的位置，推斷每行實際功能（例如 SpeedDial **衛星菜單上的「添加筆記」圖標** vs **底部主 FAB／展開錨點** vs 僅為標籤的 static 行）。在 `thinking` 中用一句話說明視覺依據後，**只選定其中一行**作為本步目標，且 `do(Tap)` 的座標 **必須與該行地圖上的 `pos` 逐字相同**。**禁止**僅因任務裡出現「FAB／右下角加號」就機械選取 **Y 最大或 size 最大** 的一行而不看截圖。已確認 **FAB／SpeedDial 菜單已展開** 且本步要進入「添加筆記／Add note」等時，應優先選**菜單內衛星項對應**的那一行，避免再次點擊 **FAB 錨點** 行導致收合菜單（與【浮層／FAB 展開菜單】一致）。
"""

# 列表/抽屜/長菜單：目標暫不可見時 **先滑動**（強制順序；主線 + 變異共用）
SCROLL_WHEN_TARGET_NOT_VISIBLE = """
【目標未出現於當前 UI 地圖時：先滑動（強制）】：
1. **觸發條件（同時滿足更嚴格）**：你根據【核心任務】/【全局執行規劃】/當前子任務，下一步需要點擊或進入的**目標文案或 Activity 名**（如 `Settings`、`設置`、規劃裡寫明的菜單項）在**當前完整 UI 語義地圖正文中**找不到與之對應的一行（無該字樣的條目）；且截圖上當前為**導航抽屜已打開、側邊列表、長菜單、RecyclerView 列表**等明顯可滾內容區。
2. **本步硬性要求**：在上述條件下，**下一動作必須**輸出 **`do(action='Swipe', element=[x1,y1,x2,y2], ms=400)`**，在**抽屜/列表主體的可滾動區域內**做一次或多次上下滑（例如中線附近自下向上、再自上向下），使更多菜單項曝光。**禁止**在本步（此條件首次滿足時）將 `action` 設為對**「打開抽屜」/漢堡/`Navigate up` 與上一動作相同的座標**的重複 Tap，也**禁止**在 thinking 中寫成「目標不存在」「需再點頂部菜單加載」等而**跳過滑動**——除非地圖上已明確包含該目標行。
3. **已滑動之後**：待下一步截圖與地圖更新，若已出現目標項的 `pos`，則改為 **Tap 且座標與該行逐字一致**；若仍無，可**繼續 Swipe**（換方向或幅度），仍優先滑動而非重複關開抽屜。
4. **Swipe 幾何**：起訖點須落在列表/抽屜內容區，**不要**從系統狀態欄或底部系統導航條起手。
"""

# 灰色/置灰：僅作視覺與無效 Tap 的行為預告，不在此引導「必須先開某開關」等前置決策（主線 + 變異共用）
GRAY_DISABLED_OR_NO_RESPONSE_PROTOCOL = """
【灰色/置灰與點擊無反應】：
截圖上**明顯偏灰、半透明、褪色**的文案或按鈕，在 Material/Android 中常表示 **disabled / 不可用**，點擊可能**完全無效**。僅供你在 `thinking` 中評估控件狀態；**請仍以完成主任務／當前子任務的規劃路徑為第一優先**，本節不提供「必先完成某前置條件再上點其它項」的流程指引。
- **【歷史重複 Tap 禁止】**：若【最近 5 步決策鏈歷史】中已出現 **≥2 次**文案與座標皆相同的 `do(action='Tap', element=[同一 x,y])`，本步 **嚴禁**再輸出同一 Tap；在不偏離主任務的前提下，可改為 **Swipe**（列表區內）、**LongPress**、**Back**、或換用地圖中**不同座標且與子任務一致**的控件；不得在無新線索時機械重複同一 Tap。
- 仍須遵守：若發起 Tap 且地圖有對應行，`element` **須與該行 `pos` 逐字一致**；不得憑空編造座標。
"""

TEST_ACCOUNT_PROTOCOL = """
【Bench 测试账号（cases.json ``test_account``）】：
若系统提示中含「【Bench 测试账号】」或「测试账号」小节（含邮箱/密码），且当前界面为登录、注册、绑定账号、输入凭据：
1. **必须**使用小节中的邮箱与密码，**禁止**编造、试探其它账号或留空跳过（除非任务明确不要求登录）。
2. 先 Tap/聚焦邮箱框再 `Type`/`Replace` 邮箱；再对密码框同样操作。若小节给出 `resourceId`（如 `m_login_email`），在 UI 地图中优先匹配对应输入框行的 `pos`。
3. 密码含 `&`、`@`、空格等时须**整段**输入；设备侧可走 ADB Keyboard，你在 `action` 的 `text='…'` 中仍须写全明文。
4. 登录成功或进入主界面后，继续执行原主线/子任务，勿在同一登录页反复换号重试。
"""

FAB_OVERLAY_PROTOCOL = """
【浮層 / SpeedDial / FAB 展開菜單（必須遵守）】：
1. 若截圖中可見右下角「+」、FAB 周圍圓形/扇形衛星按鈕、半透明遮罩、BottomSheet 或從 FAB 長出的快捷圖標，視為「菜單已由 FAB 打開」，**禁止再次 Tap 同一個 FAB 錨點座標**，否則極易關掉菜單造成死循環。
2. FAB 菜單已展開時：下一動作**必須**改為 Tap **菜單內項目**——在 UI 地圖中查找對應文案行並使用該行的 **`pos=[x,y]`**（可為 [clickable] 或帶文案的 [static]）；不要只盯 [clickable] 而忽略已有 `pos` 的菜單行。若主任務需要先進「筆記編輯」再在**圖片欄側**點相機，則在 FAB 上優先選「添加筆記／Add／Note」類入口進編輯；**不要把 FAB 衛星上的相機與「編輯頁圖片欄旁的相機」混為一步**，除非文案明確要你點的就是 FAB 衛星上的相機。
3. **上一步剛 Tap 過 FAB**：若當前截圖相對先前已多出菜單/新圖標，thinking 裡 **不得再寫**「現在必須先點右下角加號」，應立刻辨識並點擊浮層內下一個控件。
4. 若地圖未列出浮層控件但截圖可見圖標，可比對截圖選可點區域中心發起 Tap，座標仍須沿用本協議中的 `pos` 規則（與地圖一致）。
"""

BLOCKING_SETUP_PROTOCOL = """
[Blocking setup / first-run onboarding protocol]
When the current screen does not match the target task, but the screenshot shows a blocking first-run or setup flow, finish that setup before continuing the original task. This includes language selection, welcome screens, privacy/terms consent, region/theme selection, import-data prompts, permission explanation screens, and other startup wizards.

If a Continue/Next/Start/Pick/Agree/OK/Done-style button has already been tapped and the screen did not advance, do not repeat the same button tap. First check whether the page requires a prerequisite choice such as a list item, radio option, language, region, theme, account mode, or consent checkbox.

Default safe-choice order for prerequisite selections:
1. English.
2. The system/device language if visually obvious.
3. A recommended, highlighted, or preselected option.
4. The first visible reasonable option.

After selecting the prerequisite item, tap the continue/confirm button. If recent history or error_inference says a prerequisite selection may be missing, the next action must try that prerequisite as the main action instead of repeating the original button.
"""

REMOTE_CONTENT_DRIFT_PROTOCOL = """
[Remote content drift / volatile feed protocol]
Some tasks depend on remote content such as YouTube videos, recommendation feeds, search results, web pages, server API lists, news feeds, or cloud files. These items can change over time, especially when the app version is historical. Do not fail solely because an old title, thumbnail, ranking, recommendation position, or search-result order is no longer visible.

If the case mission provides a stable external content fixture, use it only as a fallback when the original remote content or current recommended/listed item is unavailable, no longer opens, or cannot be found through the original UI path. Prefer the explicit fixture URL over inventing a URL from memory.

When using a fixture, preserve the original trigger semantics. For example, if the crash path is "open any playable YouTube video, then use share/download/playback controls", the fixture video may replace the unavailable video. If the root cause depends on a specific URL, channel, playlist, media format, account, age restriction, live stream, or exact content identity, do not replace it with a generic fixture.

Valid ways to open fixture content include app search, URL paste/open-link flows, share/deep-link entry points, or any normal in-app route that reaches the same content detail/player screen. After reaching the fixture content, continue with the original next action.
"""

EXTERNAL_INTENT_CONFIRMATION_PROTOCOL = """
【外部系統頁面 / 中間確認頁處理（通用協議）】：
1. 如果當前 Activity 屬於系統組件或外部應用，例如 Camera、Gallery/Photo Picker、File Picker、Permission、Account Chooser、Share Sheet、Document Picker、Crop Image、Map/Location Settings、System Settings，不要把它當作普通應用頁面。它通常遵循：觸發業務動作 → 進入外部頁面 → 完成選擇/拍攝/授權/配置 → 進入確認/預覽頁 → 點擊確認/保存/使用/完成 → 返回目標 App。
2. 當截圖或 UI Map 出現以下信號時，說明可能已經進入結果確認頁，而不是仍停留在初始操作頁：Cancel / Retake / Use / OK / Done / Save / Choose / Select / Allow / Confirm / Check / Accept 等文案；預覽圖、縮略圖、文件名、已選中狀態、裁剪框、拍照後的圖片預覽；頁面仍在外部 Activity，但同一主操作（如快門、選擇、上傳、同步）已經執行過一次。
3. 在確認頁/預覽頁中，**禁止機械重複點擊剛才的主操作按鈕**（例如相機快門、選擇入口、上傳入口）。下一步應優先尋找確認/保存/使用/完成類控件；如果 UI Map 未識別確認控件，可以基於截圖選擇明顯的確認區域，但必須在 `thinking` 中說明截圖依據。
4. 若無法確定確認入口，優先嘗試 Back/Cancel 返回目標 App 或重新選擇路徑，不要在外部系統頁面連續重複同一 Tap。只有當截圖明確仍處於初始操作態，且最近沒有重複點擊同一坐標時，才可再次執行主操作。
"""

COMMON_PROTOCOL = """
【動作規範 (嚴格遵守格式)】：
1. do(action='Tap', element=[x, y]) : 點擊座標。
2. do(action='Swipe', element=[x1, y1, x2, y2], ms=400) : 滑動（必須提供 4 個數字）。
3. do(action='Type', element=[x, y], text='內容') : 先點目標輸入框再追加文本；`element` 須與該欄位在地圖中的 **pos** 逐字一致。**禁止**在 `thinking` 裡寫了 `pos=[x,y]` 卻在 `action` 裡只輸出無座標的 Type。僅當已連續確認光標在該框內時才可省略 `element` 只寫 `text`。(请不要输入中文)
4. do(action='Clear', element=[x, y]) : 清空輸入框文本。
5. do(action='Replace', element=[x, y], text='內容') : 點擊、清空並替換文本。
6. do(action='LongPress', element=[x, y]) : 長按座標 (約 1.5 秒)。
7. do(action='Back') | do(action='Enter') : 系統按鍵。

""" + SCROLL_WHEN_TARGET_NOT_VISIBLE + GRAY_DISABLED_OR_NO_RESPONSE_PROTOCOL + BLOCKING_SETUP_PROTOCOL + REMOTE_CONTENT_DRIFT_PROTOCOL + """
【坐標系統定義】：
1. 你在 UI 地圖中看到的 `pos=[x, y]` 是真實的物理像素坐標。
2. 你的 `do(action='Tap', element=[x, y])` 必須直接引用地圖中的物理坐標。

【Tap 與 UI 地圖一致（強制）】：
1. **只要地圖中某一行已給出 `pos=[x, y]`**，你決定點擊該行所描述的控件時，`element=[x, y]` 必須與該行 **逐字相同** 地抄寫，禁止沿用上一動作或其它控件的座標，禁止在已有 pos 時另憑感覺改數字。
2. **`[static]` vs `[clickable]`**：`[static]` 常見於頂欄應用名、副標題文字等，**不要用這些行的 pos 去冒充「加號 / Add / FAB」**；任務要求點加號時，`action` 的座標必須來自地圖裡 **Add 或等效新建入口** 那一行的 `pos`，與 `thinking` 中自述的目標行一致。
3. `thinking` 若寫明要點某個控件（例如「Add」）或寫出 **`pos=[267,379]`** 或 **「坐标 / 座標為 [267,379]」** 這類方括號座標，則 `action` 裡的 Tap **必須使用該組數字**；口述與輸出不一致視為錯誤。
4. **僅當**地圖中完全找不到目標控件、沒有任何一行帶 `pos` 時，才可依截圖估點，並在 `thinking` 註明「地圖無該項」。
""" + SAME_LABEL_VISION_PROTOCOL + EXTERNAL_INTENT_CONFIRMATION_PROTOCOL + """
【坐標網格說明】：
當截圖上出現紅/藍輔助網格時，網格線標註的是設備物理像素坐標。橫向數字表示 x 坐標，縱向數字表示 y 坐標；主線默認每 100px 一條，淺線通常為 50px 輔助線。網格只用於估計坐標，不改變真實點擊坐標。
如果 UI Map 沒有目標控件的 pos，請用網格估計控件中心。例如右上角確認按鈕位於 x=750 附近、y=75 附近，則應輸出 `element=[750,75]`，不要沿用輸入框或上一動作的坐標。

正確示範：
地圖顯示：Add Activity: [clickable] pos=[912,108]
你必須輸出：do(action='Tap', element=[912,108])

【次要風險推斷 error_inference（必填欄）】：
- 若在本步為推進主任務做決策時，你**順帶覺察**主任務在**後續某環節**可能會遇到問題（僅備註給後續熔斷反思／日誌，**不要求本步去解决**），在 `"error_inference"` 中用一句中文簡述。
- **若無此種次要擔憂、或本步進展正常**：必須填 `""`（空字符串）。
- `error_inference` **不得取代** `thinking`、`action` 作為主要決策；主路仍須對齊主任務／子任務。

【返回 JSON 格式】：
{{
  "subspace_name": "當前頁面名",
  "thinking": "思考邏輯...",
  "action": "do(...)",
  "finished": false,
  "error_inference": ""
}}
"""

COMMON_PROTOCOL = COMMON_PROTOCOL + FAB_OVERLAY_PROTOCOL + EXTERNAL_INTENT_CONFIRMATION_PROTOCOL + BLOCKING_SETUP_PROTOCOL + REMOTE_CONTENT_DRIFT_PROTOCOL
