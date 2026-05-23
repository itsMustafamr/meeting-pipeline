# meeting-pipeline

A zero-cost, fully local Mac pipeline that turns any meeting recording into a speaker-labeled transcript plus a structured summary, automatically.

You hit record in OBS at the start of a meeting and stop at the end. The pipeline takes it from there: a few minutes later, a `transcript.md` and `summary.md` appear next to the recording.

No Zoom Pro. No Otter / Granola / Fireflies. No cloud APIs. Everything runs on your laptop.

## Why this design works without Zoom Pro

OBS records your microphone on audio track 1 and the call's system audio (Zoom, Meet, Teams, FaceTime, phone) on audio track 2. That means **you are already separated from the diarization problem**. WhisperX only needs to figure out how many other people were on the call and which segment is which, never "is this me or someone else." That single architectural choice is what lets a free local pipeline match the output of paid services for one-on-ones and small group calls.

## Pipeline

```
recording.mkv (OBS, 2 audio tracks)
    |
    v
ffmpeg splits -> mic.wav + system.wav (16kHz mono)
    |
    +-- WhisperX on mic.wav .................. all segments labeled "Me"
    |
    +-- WhisperX + pyannote on system.wav .... SPEAKER_00, SPEAKER_01, ...
    |
    v
merged chronologically by timestamp -> transcript.md
    |
    v
Ollama (qwen2.5:14b) reads transcript -> summary.md
    |
    v
~/Movies/<meeting>_processed/{transcript.md, summary.md}
```

A LaunchAgent runs the pipeline in `--watch` mode from login, so you never have to start anything manually.

## Hardware and OS

- macOS Ventura or later (ScreenCaptureKit is the easy system-audio path)
- Apple Silicon recommended. M-series is what this was tuned on.
- 16GB unified memory minimum. `qwen2.5:14b` is about 9GB resident. On 16GB you may want to drop to `qwen2.5:7b`. On 32GB+ you are fine.
- A few minutes of patience on first run: WhisperX downloads `large-v3` (~3GB), the alignment model (~1GB), and pyannote (~100MB).

## Setup

The setup is a one-time pass. Budget 30 minutes including model downloads.

### 1. Install the OS-level tools

```bash
brew install ffmpeg uv ollama
brew install --cask obs
```

### 2. Pull the LLM

```bash
ollama serve &                    # daemon, leave running
ollama pull qwen2.5:14b           # or qwen2.5:7b if RAM-constrained
```

### 3. Get a HuggingFace token and accept the pyannote terms

The diarization model is gated. You need a HuggingFace account and you need to accept the model license once.

1. Token: <https://huggingface.co/settings/tokens> (read access is enough)
2. Accept: <https://huggingface.co/pyannote/speaker-diarization-3.1>
3. Accept: <https://huggingface.co/pyannote/segmentation-3.0>

Then put the token in your shell config (and in the LaunchAgent plist, see step 6):

```bash
echo 'export HF_TOKEN=hf_xxx' >> ~/.zshrc
source ~/.zshrc
```

### 4. Configure OBS for two-track audio

In OBS, **Settings -> Audio**, set:

- Mic/Auxiliary Audio: your microphone (built-in or USB).
- Desktop Audio: your system audio source. On Ventura+ this is **macOS Audio Capture (Beta)** using ScreenCaptureKit. If that doesn't appear, install [BlackHole 2ch](https://existential.audio/blackhole/) and route your system audio through a Multi-Output Device.

Then in **Settings -> Output -> Recording**:

- Recording Format: `mkv` (the matroska container survives crashes; you can remux to mp4 later if needed)
- Recording Path: `~/Movies`
- Audio Track: enable **Track 1 and Track 2**

Finally, in the **Audio Mixer** panel (bottom of the main OBS window), click the cog on each source -> Advanced Audio Properties:

- Mic source: tracks `1` only
- Desktop Audio: tracks `2` only

That gives you a `.mkv` with mic on track 1 and call audio on track 2, which is exactly what the pipeline expects.

> Single-track fallback: if you forget to enable Track 2, the pipeline still produces a usable transcript by diarizing the whole mixed file. You just lose the clean "Me" label.

### 5. Install the pipeline

```bash
cd ~/Local/meeting-pipeline      # or wherever you've cloned the repo
uv venv
source .venv/bin/activate
uv pip install -e .
```

Smoke test:

```bash
python meeting_pipeline.py --help
```

Quick one-shot test on a real file:

```bash
python meeting_pipeline.py ~/Movies/some_test_recording.mkv
```

Output lands in `~/Movies/some_test_recording_processed/`.

### 6. Install the LaunchAgent (auto-start on login)

```bash
# Make a logs directory the plist points at.
mkdir -p ~/Local/meeting-pipeline/logs

# Copy the template, then edit it.
cp launchagent.plist.template ~/Library/LaunchAgents/com.meetingpipeline.plist
```

Open `~/Library/LaunchAgents/com.meetingpipeline.plist` and replace every `{{PLACEHOLDER}}`:

- `{{USERNAME}}` -> your macOS short username (run `whoami`)
- `{{HF_TOKEN}}` -> your HuggingFace token

Load it:

```bash
launchctl load -w ~/Library/LaunchAgents/com.meetingpipeline.plist
```

Verify it's running:

```bash
launchctl list | grep meetingpipeline
tail -f ~/Local/meeting-pipeline/logs/pipeline.out
```

Drop any `.mkv` into `~/Movies` and watch the log. The pipeline waits 30 seconds after the file stops growing before it touches it, so OBS can finish flushing.

## Daily use

1. Open OBS, click **Start Recording**.
2. Have the meeting.
3. Click **Stop Recording**.
4. Walk away. The pipeline processes the file in the background.
5. Open `~/Movies/<meeting>_processed/summary.md` when you're ready.

That's the whole loop.

## CLI

```bash
# One-shot
python meeting_pipeline.py recording.mkv

# Watch a folder (the LaunchAgent does this)
python meeting_pipeline.py --watch ~/Movies

# Skip the LLM summary
python meeting_pipeline.py recording.mkv --no-summary

# Hint pyannote with a known speaker count (works better)
python meeting_pipeline.py recording.mkv --num-speakers 3

# Debug logs
python meeting_pipeline.py recording.mkv --log-level DEBUG
```

## Output

`transcript.md`:

```markdown
# Transcript: meeting_2026-05-23

**Me** _[00:00:03]_

Hey, thanks for jumping on. I wanted to walk through the results...

**SPEAKER_00** _[00:00:42]_

Right, so the verifier agent, how are you handling the compilation errors?

**Me** _[00:00:51]_

Good question. We have a repair loop that catches them and...
```

`summary.md`:

```markdown
## Overview
3 to 5 sentences.

## Key Decisions
- bullet
(or "None")

## Action Items
- [Owner]: action
(or "None")

## Open Questions / Follow-ups
- bullet
(or "None")

## Notable Quotes
- "quote" - Speaker
```

## Performance

Measured on an M3 Max, 36GB. CPU only (CTranslate2 has no MPS backend yet, so Whisper runs `int8` on the CPU. Plenty fast.)

| Recording length | Transcribe + diarize | Summary | Total wall time |
|---|---|---|---|
| 10 min | ~2 min | ~30s | ~2.5 min |
| 30 min | ~6 min | ~1 min | ~7 min |
| 60 min | ~12 min | ~2 min | ~15 min |
| 120 min | ~25 min | ~4 min | ~30 min |

First run adds ~5 minutes for model downloads.

## Troubleshooting

**`HF_TOKEN is not set`** -> Step 3 above. Add it to your shell config and to the LaunchAgent plist.

**`Could not download pyannote/speaker-diarization-3.1`** -> You haven't accepted the model terms on HuggingFace. Visit the two URLs in step 3 while logged in.

**OBS records but Track 2 is silent** -> macOS Screen Recording permission is not granted. System Settings -> Privacy & Security -> Screen Recording -> add OBS, then restart OBS.

**Single-track recording even though Track 2 was enabled** -> Check Advanced Audio Properties in OBS. The Desktop Audio source needs Track 2 (and only Track 2) checked. The pipeline will still produce a transcript, just without the clean "Me" label.

**Summary step fails, transcript is fine** -> The Ollama daemon isn't running, or the model isn't pulled. Run `ollama serve` in another terminal, then `ollama pull qwen2.5:14b`.

**Process gets OOM-killed on a long meeting** -> Drop `WHISPER_MODEL` to `medium` or the Ollama model to `qwen2.5:7b` at the top of `meeting_pipeline.py`.

**LaunchAgent isn't picking up new files** -> Check the logs at `~/Local/meeting-pipeline/logs/pipeline.err`. Common cause: the venv path in the plist doesn't match where you actually put the repo.

**Reload the LaunchAgent after editing**:
```bash
launchctl unload  ~/Library/LaunchAgents/com.meetingpipeline.plist
launchctl load -w ~/Library/LaunchAgents/com.meetingpipeline.plist
```

## File layout

```
meeting-pipeline/
├── meeting_pipeline.py
├── README.md
├── CLAUDE.md
├── pyproject.toml
├── launchagent.plist.template
├── LICENSE
├── .gitignore
└── logs/                                # written by the LaunchAgent
    ├── pipeline.out
    └── pipeline.err

~/Library/LaunchAgents/
└── com.meetingpipeline.plist            # generated from the template

~/Movies/                                # the watched folder
├── meeting_2026-05-23.mkv
└── meeting_2026-05-23_processed/
    ├── transcript.md
    └── summary.md
```

## What's not in v1

These are deferred, not impossible.

**v2: voice enrollment.** Run `python meeting_pipeline.py --enroll Adarsh path/to/sample.wav` once per known person. The pipeline embeds the sample with pyannote's speaker recognition and, on future meetings, replaces `SPEAKER_00` with `Adarsh` automatically. Enrollments live in `~/meeting-pipeline/known_speakers/` as pickled embeddings + a name map.

**v3: Claude API summary backend.** A `--summary-backend [ollama|claude]` flag. Costs a few cents per meeting but the summaries are noticeably better, especially for long, technical calls. Worth turning on for important meetings while keeping Ollama as the default.

## Design notes

**Why WhisperX rather than mlx-whisper or whisper.cpp.** Both are faster on Apple Silicon. Neither bundles alignment + diarization in one library. WhisperX wraps faster-whisper, pyannote, and word-level alignment together, and `int8` on CPU is fast enough on M-series that the speed win isn't worth maintaining a second pipeline.

**Why Qwen 2.5 14B rather than Llama 3.1 8B.** Qwen 2.5 follows structured-output instructions more reliably on long contexts, which is exactly the job here. The 14B's 9GB on-disk footprint is fine on any modern Mac.

**Why a LaunchAgent instead of a cron job or a Shortcuts trigger.** LaunchAgents are the native macOS way to run something at login that survives reboots. `cron` works but doesn't see your environment cleanly. Shortcuts is cute but adds a UI dependency we don't need.

**Why merge by start timestamp instead of doing one diarization pass over the mixed audio.** Mixed audio means pyannote has to distinguish "Me" from everyone else, which is exactly the problem two-track recording solves. Merging by start timestamp is essentially free and produces a cleaner result.

## License

MIT. See `LICENSE`.
