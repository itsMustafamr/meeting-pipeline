# Build Instructions for Claude

You are building this project. The user has handed you this repository and asked you to complete the implementation. The draft `meeting_pipeline.py` and `README.md` are starting points, not the spec. This document is the spec. If the draft and this doc conflict, this doc wins.

---

## What you are building

A zero-cost, fully local Mac pipeline that turns any meeting recording into a speaker-labeled transcript plus a structured summary, automatically.

The flow:

1. User records a meeting in OBS Studio. OBS captures their mic on audio track 1 and the call's system audio (Zoom, Meet, Teams, FaceTime, phone audio) on audio track 2, then writes a 2-track `.mkv` to `~/Movies`.
2. A LaunchAgent runs the pipeline in `--watch` mode from login. A watchdog observer detects the new `.mkv`, waits for OBS to finish writing it, then processes.
3. `ffmpeg` splits the file into two 16kHz mono WAVs.
4. WhisperX (Whisper large-v3) transcribes the mic track and labels everything "Me". WhisperX + pyannote.audio transcribes and diarizes the system track into SPEAKER_00, SPEAKER_01, etc.
5. Segments from both tracks are merged chronologically by start timestamp into `transcript.md`.
6. The transcript is fed to a local Ollama model (qwen2.5:14b) which produces `summary.md` with Overview, Key Decisions, Action Items, Open Questions, and Notable Quotes sections.
7. Both files land in `~/Movies/<meeting_name>_processed/`.

The architectural insight that makes this work without Zoom Pro: by recording mic and system audio on separate tracks in OBS, the user is already separated from the diarization problem. pyannote only needs to figure out how many other people were on the call and which segments belong to which, never "is this the user or someone else."

---

## Target environment

- macOS, recent enough for ScreenCaptureKit (Ventura+).
- Apple Silicon (script is tuned for M-series, but should run anywhere).
- Python 3.10-3.12 via `uv`.
- 16GB+ RAM (qwen2.5:14b takes ~9GB; bump to 7b if memory-constrained).

---

## Code style requirements

These are non-negotiable. They apply to all generated Python, comments, docstrings, README prose, the LLM summary prompt, and any other text output.

- **No em dashes anywhere.** Use hyphens, commas, or restructured sentences instead.
- Casual-professional tone in docs and any printed output.
- Concise. Copy-paste-ready outputs. No filler text.
- Direct and honest. No diplomatic hedging when a design choice is bad; say so and propose an alternative.

---

## Tech stack and reasoning

| Layer | Choice | Why |
|---|---|---|
| Recording | OBS Studio | Free, supports per-track audio recording, available via Homebrew Cask. |
| System audio | ScreenCaptureKit (preferred) or BlackHole 2ch (fallback) | ScreenCaptureKit is native on Ventura+ and needs no third-party kext. BlackHole is the standard fallback. |
| Audio extraction | ffmpeg | Universal. Splits 2-track `.mkv` into separate WAVs in one command. |
| STT | WhisperX (Whisper large-v3) | Wraps faster-whisper + pyannote + word-level alignment in one library. Runs on CPU on Apple Silicon (no CTranslate2 MPS yet), but int8 quantization is plenty fast on M-series. |
| Diarization | pyannote.audio (speaker-diarization-3.1) via WhisperX | Industry standard, free with HuggingFace account. |
| File watching | watchdog (Python) | Standard, reliable. |
| Auto-start | macOS launchd LaunchAgent | Native, no dependencies, survives reboots. |
| LLM summary | Ollama + qwen2.5:14b | Free, runs locally, 9GB on disk, fits in 16GB+ RAM. Good enough for meeting summaries. |
| Python env | uv | Fast, modern, handles WhisperX's gnarly dependency tree better than pip alone. |

Alternatives considered and rejected:
- mlx-whisper would be faster on Apple Silicon than WhisperX, but doesn't bundle alignment + diarization. Not worth the extra code in v1.
- whisper.cpp is also fast but lacks diarization integration.

---

## Final file layout

```
meeting-pipeline/                 (this repo)
├── meeting_pipeline.py
├── README.md
├── CLAUDE.md                     (this file)
├── pyproject.toml
├── LICENSE
├── .gitignore
└── launchagent.plist.template

~/Library/LaunchAgents/
└── com.meetingpipeline.plist     (generated from template at setup)

~/Movies/                         (watched folder)
├── meeting_2026-05-23.mkv
└── meeting_2026-05-23_processed/
    ├── transcript.md
    └── summary.md
```

Add `launchagent.plist.template` if it's not in the repo yet. The README install instructions should walk the user through editing it (username, HF_TOKEN, paths) and copying it into `~/Library/LaunchAgents/`.

---

## CLI surface

```
# One-shot (process a single file)
python meeting_pipeline.py /path/to/recording.mkv

# Watch a folder (the LaunchAgent runs this)
python meeting_pipeline.py --watch ~/Movies

# Skip the summary step (just produce the transcript)
python meeting_pipeline.py recording.mkv --no-summary
```

Required env var: `HF_TOKEN` (HuggingFace token for pyannote). Fail fast with a clear error if missing, pointing to the HF token URL and the pyannote model terms page.

---

## Output formats

**`transcript.md`** - chronological, grouped by speaker turn:

```markdown
# Transcript: meeting_2026-05-23

**Me** _[00:00:03]_

Hey, thanks for jumping on. I wanted to walk through the results...

**SPEAKER_00** _[00:00:42]_

Right, so the verifier agent, how are you handling the compilation errors?

**Me** _[00:00:51]_

Good question. We have a repair loop that catches them and...
```

**`summary.md`** - structured markdown with these exact sections:

```markdown
## Overview
3-5 sentence description.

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

---

## Implementation phases

Build v1 fully. v2 is a stretch goal worth documenting in the README. v3 is parked.

**v1 (deliver this)**
- One-shot mode + watch mode in a single script
- ffmpeg track extraction, with fallback to single-track mode if the recording only has 1 audio stream (treat the whole thing as a diarized mixed track)
- WhisperX transcription + alignment + diarization
- Chronological merge
- Ollama summary call
- LaunchAgent plist template + install instructions
- HF_TOKEN check with helpful error
- Graceful handling of partial failures (e.g. Ollama not running -> still produce transcript, log the summary failure)
- Cleanup of intermediate `.wav` files after processing

**v2 (document, don't build unless asked)**
- Voice enrollment: `--enroll <name> <audio_clip>` adds a known speaker. The pipeline matches new diarized segments against enrolled embeddings using pyannote's speaker recognition. Replaces "SPEAKER_00" with the real name automatically.
- Store enrollments in `~/meeting-pipeline/known_speakers/` as pickled embeddings + name mapping.

**v3 (parked, mention as future option)**
- Claude API summary instead of local Ollama. Better quality, costs a few cents per meeting. `--summary-backend [ollama|claude]` flag.

---

## Things to get right that the draft may not nail

- **File stability detection**: when watchdog fires `on_created`, the file is still being written by OBS. Wait until file size hasn't grown for ~30s before processing.
- **Model load order**: load Whisper, transcribe, free it, then load align model, free it, then load diarize model, free it. Don't hold all three in memory at once. Use `gc.collect()` between stages.
- **Long meetings**: 2+ hour meetings may exceed Qwen 2.5's effective context for summarization. Cap `num_ctx` at 32768 for now. Consider chunked summarization if transcripts get bigger, but probably not needed for v1.
- **Two-track vs one-track input**: handle both. If the user forgets to enable Track 2 in OBS, the script should still produce a usable (if un-personalized) transcript.
- **Speaker count hints**: pyannote does better when given a hint. Consider adding `--num-speakers N` flag for cases where the user knows. Default to auto-detect.
- **macOS Screen Recording permission**: OBS needs this granted in System Settings -> Privacy. Mention in README troubleshooting.
- **First-run model downloads**: large-v3 (~3GB), pyannote (~100MB), and the alignment model (~1GB) download on first use. Warn the user.

---

## Testing checklist

Before declaring done, run these:

- [ ] Record a 2-minute test meeting in OBS with the user talking and a YouTube video playing as "the other speaker". Verify both speakers appear in `transcript.md` with correct labels.
- [ ] Verify `summary.md` has all five sections and isn't hallucinating attendees.
- [ ] Stop the Ollama daemon, run the pipeline, verify the transcript still gets produced and the summary step fails gracefully.
- [ ] Delete the LaunchAgent plist, reload, verify watch mode catches a new file dropped into `~/Movies`.
- [ ] Run with `HF_TOKEN` unset, verify the error message points to the right HuggingFace URL.
- [ ] Process a 1-hour recording, time it, document the runtime in the README.

---

## Deliverables expected

When you are done, a fresh user should be able to:

1. `git clone` the repo and `cat README.md`.
2. Run one setup pass and have a working pipeline.
3. Hit record in OBS at the start of any meeting and stop at the end.
4. Walk away. The pipeline produces transcript + summary automatically.

Build it.
