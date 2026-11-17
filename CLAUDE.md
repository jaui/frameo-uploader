# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Windows tkinter GUI (German UI) for sending photos to Frameo digital photo frames. It does **not** implement the Frameo/SecureDeviceGrid protocol itself — it shells out to the bundled GPL-3.0 Go CLI `unframeo` (`bin/unframeo.exe`, from github.com/borje/unframeo; pinned commit in `bin/ENGINE.txt`). The engine source is a git submodule in `third_party/unframeo`, pointing at the fork github.com/jaui/unframeo (remote `upstream` = borje/unframeo) and pinned to the reviewed commit; after cloning run `git submodule update --init`. To update: fetch `upstream`, review, check out the new commit, push it to the fork, rebuild only via `tools\build-engine.ps1`, record commit, Go version and SHA-256 in `bin/ENGINE.txt`, and commit the new pin together with the binary. The build is reproducible: same commit + same Go version ⇒ identical SHA-256. Run `govulncheck ./...` in `third_party/unframeo` with the pinned toolchain (`GOTOOLCHAIN=go1.26.11`); `-mode=binary` on the stripped `bin/unframeo.exe` gives false positives (no symbols) — scan an unstripped build instead. User-facing docs are in `README.adoc` (German, with an English summary at the end).

Conventions: UI strings, log messages, comments, docstrings and test method names are German (`test_koppeln`, `test_senden`). Keep new code consistent with that. The project is GPL-3.0-or-later because it redistributes the engine.

## Commands

```powershell
python -m pip install -r requirements.txt   # pillow (required), tkinterdnd2 (optional DnD), pyinstaller (build only)
python run.pyw                              # run from source (or: python -m frameo_uploader with src on PYTHONPATH)

python -m unittest discover -s tests                         # all tests
python -m unittest discover -s tests -p test_engine.py       # one file
python -m unittest discover -s tests -k test_senden          # one test by name pattern

# Build the fake engine once (Go 1.22+); engine/GUI-flow tests are skipped without it
cd tests\fake_engine; go build -o ..\bin\fake-engine.exe .

python tests\smoke_send.py     # visual end-to-end run against fake engine, takes screenshots
python tests\smoke_gui.py      # open window, screenshot, quit

tools\build-engine.ps1         # build bin\unframeo.exe from third_party\unframeo with pinned Go (-Toolchain, default go1.26.11)
tools\build-exe.ps1            # PyInstaller one-file -> dist\FrameoUploader.exe (bundles assets\ and bin\)
python tools\make-icon.py      # regenerate assets\icon.ico
```

No linter/formatter is configured. Tests insert `src/` into `sys.path` themselves; there is no package install step.

## Architecture

```
gui.py (tk main thread) ──queue──> worker thread ──> engine.Engine ──subprocess──> unframeo.exe
                                                 └─> imageprep.WorkArea (resize to temp dir)
                                                 └─> usbdcim (PowerShell scripts in assets/ via Shell.Application/MTP)
```

- **`engine.py`** — wraps `unframeo` as a subprocess. Every call is `[exe, "-config", <config.json>, ...global flags..., <command>, ...]`. Output (stdout+stderr merged) is **parsed from human-readable text**, not JSON: `frames()` parses `[*] name peer paired YYYY-MM-DD` rows, `info()` parses two-space-separated `Key  Value` lines, `send()` counts `Sent X to Y as N.` lines for progress. Non-zero exit → `EngineError` whose message comes from `translate()`, an ordered substring→German-message table (`_HINTS`; first match wins, so specific needles must precede generic ones like `"configuration"`/`"permission"`). Each run has a watchdog timer that kills the process. One `Engine` instance is shared by all GUI work, so it tracks **all** running processes (`_procs`): `cancel()` terminates every one and makes further `_run` calls raise `EngineError("Abgebrochen.")` until `reset_cancel()`; `_run` never clears the flag itself. Popen uses `CREATE_NO_WINDOW`.
- **`gui.py`** — single `App` class (subclasses `TkinterDnD.Tk` when tkinterdnd2 is importable, else `tk.Tk`). Tabs: Senden (0), Einrichten (1), USB-Kabel, Info. All blocking work goes through `_background(fn)` on a daemon thread; workers must **never touch widgets** and instead `_post(kind, payload)` onto `self.q`, which `_poll_queue` drains every 80 ms on the Tk thread (`"call"` posts a callable to run on the main thread). Concurrency model: exclusive operations (send, pair, permission, forget, USB copy) start with `_begin_exclusive()` (sets `busy`, disables `_busy_widgets` + frame combo, clears `_cancel_event` and the engine cancel flag) and end with `_set_busy(False)`. Every other engine/USB action must start with `if self._refuse_if_busy(): return`. `_cancel()` sets `_cancel_event` (checked by `WorkArea.prepare(stop=...)`) and calls `engine.cancel()`. Persistent UI options live in a `Settings` object (`%APPDATA%\frameo-uploader\settings.json`).
- **`imageprep.py`** — `collect_files` only accepts `SUPPORTED_EXTENSIONS` (also for explicitly chosen/dropped files; rejects go to `skipped`). `WorkArea` is a temp dir; `prepare()` runs `prepare_one` in a thread pool (≤6) and calls `on_item(done, item)` in input order for progress; `prepare_one` downsizes to the frame's long side (from `engine.info()` screen size, fallback 1920), applies EXIF orientation, flattens transparency and saves JPEG with **sanitized** EXIF (orientation reset to 1). Privacy rule: GPS IFD, Artist, MakerNote, owner/serial/unique-ID tags and XMP are always removed (`_strip_private`); a JPEG that needs no resize gets its metadata segments rewritten losslessly (`_rewrite_jpeg_metadata`, scan data untouched) and is only passed through as the original when there was nothing to remove. Capture date is read from the Exif sub-IFD first (`DateTimeOriginal`) and set as the output file's mtime — this matters because **unframeo never reads EXIF: `Media.capture_date` is the file's mtime** (`third_party/unframeo/internal/frameo/media.go`). An otherwise unchanged JPEG whose mtime differs from its EXIF date is therefore sent as a byte-identical copy with corrected mtime. The protocol's `Media` message has no location field; only `caption` (one per `send` batch), `capture_date`, crop centre and scale type. Videos and files Pillow cannot open are passed through unchanged. The send worker hands the `WorkArea` to `_finish_send` for cleanup on success.
- **`history.py`** — `SentHistory`, the per-frame send log in `%APPDATA%\frameo-uploader\sent.json`, used by "Ordner abgleichen" (`App._sync_folder`) to skip already-sent images. The frame's own media list has no names/hashes, so this is local state. Entries are keyed by the source file's SHA-256 and also store a 64-bit dHash (`p`); `find()` matches exact SHA first, then dHash within `SIMILAR_BITS`. Near-uniform images get no dHash so they don't all collide. Fingerprints are cached by path+size+mtime_ns. History is keyed by the frame's peer id (`App._history_key`), falling back to the name. The send worker maps the k-th `Sent … as N.` line to the k-th file (`SendProgress.ids`) and records each confirmed file immediately, so cancelled runs are still logged.
- **`paths.py`** — handles source vs. PyInstaller-frozen layout (`sys._MEIPASS` for bundled `assets/`/`bin/`). Pairing config defaults to `%APPDATA%\unframeo\config.json` (same location the standalone CLI uses; contains a private key).
- **`usbdcim.py`** — fallback that copies files into the frame's `DCIM` folder over MTP by invoking `assets/find-frame-device.ps1` / `assets/copy-to-dcim.ps1` with Windows PowerShell 5.1. The file list goes via a UTF-8 list file (`-ListFile`), never as a joined argument (`powershell -File` passes it as one string). The script never overwrites: name collisions are copied as `name_2.jpg` via a staging copy; output lines are `STATUS\t<index>\t<name>` and are mapped back by index. The `.ps1` files containing non-ASCII must be saved **UTF-8 with BOM**, otherwise PowerShell 5.1 misparses them.

### Test seams

- Env vars `FRAMEO_UPLOADER_ENGINE` (engine exe path) and `FRAMEO_UPLOADER_CONFIG` (pairing config path) override discovery; tests also redirect `APPDATA` to a temp dir.
- `tests/fake_engine/main.go` mimics `unframeo`'s CLI flags and output text (pair code `00000000` fails, others succeed; fixed frames "Wohnzimmer"/"Küche", 1280×800). **If you change parsing in `engine.py` or rely on new engine output/flags, update the fake engine to match the real `unframeo` output and rebuild it.**
- `test_usbdcim.py` runs `copy-to-dcim.ps1` against a plain local folder (Shell.Application accepts it like an MTP device), so USB copy logic is testable without a frame.
- `test_gui_flow.py` drives a real (withdrawn) `App`, stubs `gui.messagebox`, and pumps the Tk loop with `wait_for(predicate)` — so it needs a display and the built fake engine.
