# CrashRepro

CrashRepro is a crash-condition-guided framework for reproducing mobile app crashes from crash reports.

Given a crash report and the app source code, CrashRepro reasons backward from the failure site to infer GUI-level crash-triggering conditions, synthesize a conditioned reproduction task, validate the task with a Judge model, and execute it on a real Android device. Instead of treating crash reproduction as open-ended GUI exploration, CrashRepro uses crash-centered evidence to reduce ineffective interactions and focus execution on high-value reproduction paths.

## Overview

Mobile app crash reports often contain only the exception type, error message, and stack trace, while the concrete GUI operations, data states, and environmental preconditions required to trigger the crash are missing. CrashRepro targets this constrained crash-report setting.


## Repository Structure

```text

├── run_case.py                 # Analyzer/Judge pipeline for crash analysis and task generation
├── run_executor.py             # Dynamic Android-device reproduction executor
├── configs/                    # Case definitions and model configuration
├── src/
│   ├── crash_analyzer/         # Crash parsing, source retrieval, Analyzer/Judge reasoning
│   ├── llm_client.py           # OpenAI-compatible LLM client
│   └── model_config.py         # Model configuration utilities
├── executor/                   # Device control, VLM execution, repair, mutation, monitoring
├── maps/                       # App UI maps
├── outputs/                    # Generated crash-analysis results
├── scripts/                    # Dataset and report utilities
├── tests/                      # Unit tests
└── docs/                       # Generated evaluation reports
```

## Requirements

- Python 3.10+
- Android SDK / ADB
- A connected Android device or emulator
- OpenAI-compatible LLM API for Analyzer, Judge, repair, and mutation
- Vision-language model API for dynamic GUI execution

Install Python dependencies:

```bash
pip install -r requirements.txt
```

## Configuration

### Case Configuration

CrashRepro loads benchmark cases from `configs/cases.json` by default.

A case entry usually contains:

```json
{
  "apk_path": "path/to/app.apk",
  "crash_path": "path/to/crash_stack.txt",
  "repo_path": "path/to/android/project",
  "app_map": "maps/example_master_map.json",
  "package": "com.example.app",
  "launch_activity": "com.example.app.MainActivity"
}
```

### Model Configuration

Copy the tracked example file to create a local configuration:

```bash
cp configs/secrets.example.yaml configs/secrets.yaml
```

On Windows PowerShell, use:

```powershell
Copy-Item configs/secrets.example.yaml configs/secrets.yaml
```

Then edit `configs/secrets.yaml` with your OpenAI-compatible model settings:

```yaml
default_llm_section: llm
default_vlm_section: qwen-vl-max

llm:
  api_key: your_api_key
  base_url: https://api.example.com/v1
  model: your-text-model
  temperature: 0.2

qwen-vl-max:
  api_key: your_api_key
  base_url: https://api.example.com/v1
  model: your-vlm-model
  temperature: 0.2
```

By default, the text LLM section is used by the Analyzer, Judge, dependency repair, and mutation components. The VLM section is used by the dynamic Executor agent.

`default_llm_section` and `default_vlm_section` select the configuration sections used when no section is passed explicitly. Section names may be changed as long as these defaults point to them.

`configs/secrets.yaml` is ignored by Git and must remain local. Update `configs/secrets.example.yaml` when the configuration schema changes, but never put real API keys in the example file. To verify the VLM settings after filling in the local file, run:

```bash
python scripts/test_vlm_connectivity.py --secrets configs/secrets.yaml --section qwen-vl-max
```

## Quick Start

### 1. Generate a Crash Reproduction Task

Run static crash analysis for a configured case:

```bash
python run_case.py --case activitydiary_285 -o outputs/activitydiary_285.json
```

This runs the Analyzer/Judge pipeline and produces a structured result containing the inferred root cause, crash-triggering conditions, and GUI-level reproduction task.

### 2. Execute the Task on an Android Device

Make sure a device or emulator is connected:

```bash
adb devices
```

Then run the dynamic executor:

```bash
python run_executor.py --case activitydiary_285 --secrets configs/secrets.yaml --max-steps 120 --max-minutes 30
```

CrashRepro will launch the target app, execute the generated reproduction task, repair missing runtime dependencies when needed, mutate the task around inferred crash conditions, and monitor whether the target crash is triggered.

### 3. Run With a Specific Device

```bash
python run_executor.py --case activitydiary_285 --device emulator-5554
```

### 4. Auto-install the Case APK

If the case contains `apk_path`, CrashRepro can install the app before execution:

```bash
python run_executor.py --case activitydiary_285 --auto-install
```


## Output

The analysis output is written as JSON under `outputs/`.

## Testing

Run unit tests:

```bash
python -m unittest discover tests
```

Test VLM connectivity:

```bash
python scripts/test_vlm_connectivity.py --secrets configs/secrets.yaml --section qwen-vl-max
```

## Notes

- Ensure `adb devices` can detect the target device before running the executor.
- Paths in `configs/cases.json` should match the local machine.
- `configs/secrets.yaml` must contain valid LLM and VLM settings.
- Some cases require app-specific UI maps, launch activities, accounts, or environment setup.
- LLM and VLM calls may incur cost; verify configuration on a small case first.

## Data26 Dataset

The repository includes a `data26/` dataset with Android crash-reproduction cases collected from public GitHub issues. Each case is organized by package and issue id, and may contain:

- APK download link: the selected APK version used for reproduction. APK binaries are not committed to this repository.
- `crash/stacktrace.txt`: the crash stack trace.
- `issue/issue.json` and `issue/issue.md`: issue metadata, title, labels, body, and comments.
- `source/`: the checked-out app source snapshot when available.
- `repro/`: human reproduction artifacts, including screen-recorded videos and logs.

| Case | Issue | App | Title | Issue labels | APK | Provided assets |
| --- | --- | --- | --- | --- | --- | --- |
| `com.deniscerri.ytdl__issue_1071` | [deniscerri/ytdlnis#1071](https://github.com/deniscerri/ytdlnis/issues/1071) | YTDLnis | [Bug] Crash in FileUtil.moveFile() when backing up settings to a cust... | bug, Waiting For Release | [1.8.7.2](https://f-droid.org/repo/com.deniscerri.ytdl_108070204.apk) | crash, video x1 |
| `com.ichi2.anki__issue_20575` | [ankidroid/Anki-Android#20575](https://github.com/ankidroid/Anki-Android/issues/20575) | AnkiDroid | Java exception on cards with a leading dollar sign `$` in the answer. | 2.23 | [2.1beta16](https://f-droid.org/repo/com.ichi2.anki_20100216.apk) | crash, video x1 |
| `com.unciv.app__issue_14505` | [yairm210/Unciv#14505](https://github.com/yairm210/Unciv/issues/14505) | Unciv | 4.19.8 - Crash when changing the multiplayer string - SOLVED 4.19.9 | bug, Solved | [4.19.8](https://f-droid.org/repo/com.unciv.app_1196.apk) | crash, video x1 |
| `com.unciv.app__issue_14658` | [yairm210/Unciv#14658](https://github.com/yairm210/Unciv/issues/14658) | Unciv | The game has crashed without mods | bug | [4.19.17](https://f-droid.org/repo/com.unciv.app_1206.apk) | crash, source, video x1 |
| `org.schabi.newpipe__issue_13082` | [TeamNewPipe/NewPipe#13082](https://github.com/TeamNewPipe/NewPipe/issues/13082) | NewPipe | [FIXED IN 0.28.2] [YouTube] ContentNotAvailableException: The page ne... | bug, ASAP, YouTube, requires extractor change | [0.28.1](https://f-droid.org/repo/org.schabi.newpipe_1006.apk) | crash, source, video x1 |
| `org.schabi.newpipe__issue_13118` | [TeamNewPipe/NewPipe#13118](https://github.com/TeamNewPipe/NewPipe/issues/13118) | NewPipe | [Downloader] Cannot open downloaded file - SecurityException: does no... | bug, downloader | [0.28.8](https://f-droid.org/repo/org.schabi.newpipe_1013.apk) | crash, source, video x2 |
| `org.schabi.newpipe__issue_13156` | [TeamNewPipe/NewPipe#13156](https://github.com/TeamNewPipe/NewPipe/issues/13156) | NewPipe | [YouTube] ExtractionException: No kiosk found with the type: recent | template ignored, duplicate | [0.28.2](https://f-droid.org/repo/org.schabi.newpipe_1007.apk) | crash, source, video x1 |
| `org.schabi.newpipe__issue_13314` | [TeamNewPipe/NewPipe#13314](https://github.com/TeamNewPipe/NewPipe/issues/13314) | NewPipe | YT Video load crashing. | template ignored, duplicate | [0.28.3](https://f-droid.org/repo/org.schabi.newpipe_1008.apk) | crash, source, video x1 |
| `org.schabi.newpipe__issue_13450` | [TeamNewPipe/NewPipe#13450](https://github.com/TeamNewPipe/NewPipe/issues/13450) | NewPipe | Seeking to the end of certain videos causes a crash | bug, player | [0.28.5](https://f-droid.org/repo/org.schabi.newpipe_1010.apk) | crash, source, video x1 |
| `it.feio.android.omninotes.foss__issue_1003` | [federicoiosue/Omni-Notes#1003](https://github.com/federicoiosue/Omni-Notes/issues/1003) | Omni Notes | App crashes when adding a Location attachment | — | 6.3.1 (external; SHA-256 recorded) | confirmed steps + stack excerpt |
| `org.fossify.notes__issue_73` | [FossifyOrg/Notes#73](https://github.com/FossifyOrg/Notes/issues/73) | Fossify Notes | Crash / hang when opening a big file without newline | bug | 1.7.0 (external; SHA-256 recorded) | confirmed steps + crash signature |
| `com.agopenweb.android__issue_28` | [AgOpenGPS-Project/AgOpenWeb#28](https://github.com/AgOpenGPS-Project/AgOpenWeb/issues/28) | AgOpenWeb | Foreground-service notification crash | — | 26.6.55 (SHA-256 recorded) | confirmed crash |
| `org.xbmc.kodi__issue_27802` | [xbmc/xbmc#27802](https://github.com/xbmc/xbmc/issues/27802) | Kodi | Installing a zero-byte ZIP crashes | Resolution: Fixed, Triage: Confirmed | 21.3 | confirmed crash |

Verification status is stored in each case's `metadata.json` and `repro/verification.md`. A reproduced crash is `confirmed`.

### Human Reproduction Video

The `repro/` directories include manually recorded reproduction videos. For example, the following video shows the reproduced crash for [Unciv issue #14505](https://github.com/yairm210/Unciv/issues/14505):

<video src="data26/com.unciv.app__issue_14505/repro/Running%20Devices%20-%20My%20Application%202026-06-26%2020-48-30.mp4" controls width="420">
  Your browser does not support embedded videos. Open the reproduction video directly:
  data26/com.unciv.app__issue_14505/repro/Running Devices - My Application 2026-06-26 20-48-30.mp4
</video>

[View reproduction video](data26/com.unciv.app__issue_14505/repro/Running%20Devices%20-%20My%20Application%202026-06-26%2020-48-30.mp4)
