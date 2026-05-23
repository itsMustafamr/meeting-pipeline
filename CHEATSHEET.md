# Cheatsheet

The 30-second reference for the meeting pipeline. Pin this somewhere.

## Daily flow

1. Press `⌃⌥⌘R` to start recording (OBS lives in the menu bar)
2. Have the meeting
3. Press `⌃⌥⌘R` to stop recording
4. Process the recording:

```bash
cd ~/Local/meeting-pipeline
.venv/bin/python meeting_pipeline.py "$HOME/Movies/<file>.mkv"
```

Outputs land at `~/Movies/<file>_processed/transcript.md` and `summary.md`.

## Find the newest recording without typing the timestamp

```bash
cd ~/Local/meeting-pipeline
LATEST=$(ls -t ~/Movies/*.mkv | head -1)
.venv/bin/python meeting_pipeline.py "$LATEST"
```

## Keep the intermediate WAVs (for debugging)

Add `--keep-wavs`. The `_mic.wav` and `_system.wav` stay in the processed folder instead of being cleaned up.

```bash
.venv/bin/python meeting_pipeline.py --keep-wavs "$HOME/Movies/<file>.mkv"
```

## Inspect the audio of a past recording (no re-processing)

```bash
FILE="$HOME/Movies/<file>.mkv"
mkdir -p /tmp/audio-inspect
ffmpeg -y -i "$FILE" \
  -map 0:a:0 -ac 1 -ar 16000 /tmp/audio-inspect/mic.wav \
  -map 0:a:1 -ac 1 -ar 16000 /tmp/audio-inspect/system.wav
open /tmp/audio-inspect
```

`mic.wav` = only your voice. `system.wav` = only the other side of the call. If `system.wav` is silent or has your voice in it, BlackHole routing is off.

## Skip the summary, transcript only

```bash
.venv/bin/python meeting_pipeline.py --no-summary "$HOME/Movies/<file>.mkv"
```

## Hint pyannote with the speaker count for cleaner diarization

```bash
.venv/bin/python meeting_pipeline.py --num-speakers 3 "$HOME/Movies/<file>.mkv"
```

## Ollama controls

| Action | Command |
|---|---|
| Stop the daemon | `brew services stop ollama` |
| Start it again | `brew services start ollama` |
| One-off foreground run | `ollama serve` |
| Confirm it's up | `curl -s http://127.0.0.1:11434/api/tags` |

## Common issues

**No two-track output** — `ffprobe "$FILE" 2>&1 | grep "Audio:"` should show two `Audio:` lines. If only one, redo OBS Advanced Audio Properties (Mic on Track 1, BlackHole on Track 2).

**Summary step crashes, transcript fine** — Ollama daemon isn't running. `brew services start ollama` and re-run the pipeline (it'll re-use the transcript step, just re-runs the summary).

**HuggingFace 403 error** — accept terms at <https://huggingface.co/pyannote/speaker-diarization-community-1> while logged into your HF account.

**System audio silent during recording** — Multi-Output Device got unset. Audio MIDI Setup → right-click Multi-Output Device → "Use This Device For Sound Output". Or option-click the menu-bar speaker icon and re-select it.

**Volume keys don't work** — Background Music isn't running. Launch it from `/Applications/Background Music.app`.
