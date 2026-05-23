# Meeting Pipeline - Build Context

You are building a fully local, fully automated meeting transcription pipeline for the user (Flash). Two reference files have been handed to you alongside this doc: `meeting_pipeline.py` (a working draft) and `README.md` (setup guide). Treat them as the starting point, not the spec. Improve, refactor, restructure as needed. This doc is the spec.

---

## 1. What you are building

A zero-cost, fully local Mac pipeline that turns any meeting recording into a speaker-labeled transcript plus a structured summary, automatically.

The flow:

1. User records a meeting in OBS Studio. OBS captures their mic on audio track 1 and the call's system audio (Zoom / Meet / Teams / FaceTime / phone audio) on audio track 2, then writes a 2-track `.mkv` to `~/Movies`.
2. A LaunchAgent runs the pipeline in `--watch` mode from login. A watchdog observer detects the new `.mkv`, waits for OBS to finish writing it, then processes.
3. `ffmpeg` splits the file into two 16kHz mono WAVs.
4. WhisperX (Whisper large-v3) transcribes the mic track and labels everything "Me". WhisperX + pyannote.audio transcribes and diarizes the system track into SPEAKER_00, SPEAKER_01, etc.
5. Segments from both tracks are merged chronologically by start timestamp into `transcript.md`.
6. The transcript is fed to a local Ollama model (qwen2.5:14b) which produces `summary.md` with Overview, Key Decisions, Action Items, Open Questions, and Notable Quotes sections.
7. Both files land in `~/Movies/<meeting_name>_processed/`.

The single architectural insight that makes this work without Zoom Pro: by recording mic and system audio on separate tracks in OBS, the user is already separated from the diarization problem. pyannote only needs to figure out how many other people were on the call and which segments belong to which, never "is this Flash or someone else."

---

## 2. User context

**Hardware**: MacBook Pro with M3 Max, 36GB unified memory. macOS recent enough for ScreenCaptureKit (Ventura+).

**Technical level**: PhD candidate in CS at Iowa State, advised by Adarsh Krishnamurthy and Soumik Sarkar. Builds multi-agent LLM systems, neural rendering, parametric CAD generation. Comfortable with Python, Unix, ML pipelines, Ollama, HuggingFace. Treat him as a peer engineer, not a beginner. Skip patronizing explanations.

**Use case**: Zoom meetings with his advisors and collaborators (Adarsh, Soumik, Aditya, Vageesh, Kunjan, Mustafa, etc.), Zoom calls with industry contacts (Lennart at Prior Labs, Ian at Bayer), Iowa State internal meetings, and general phone/FaceTime calls. He wants automatic written records and summaries so he doesn't have to take notes during meetings.

**Constraints**:
- Free and local only. No paid services. No Zoom Pro. No Otter/Granola/cloud transcription.
- Runs entirely on his Mac. No Jetson involvement for this pipeline.
- Models must be free to download and run locally.

**Communication preferences (apply these to all generated code, comments, prompts, docs)**:
- No em dashes anywhere. Use hyphens, commas, or restructured sentences instead. This applies to docstrings, code comments, the LLM summary prompt, the README, everything.
- Casual-professional tone in any docs or printed output.
- Concise. Copy-paste-ready outputs. No filler.
- Direct, honest feedback. No diplomatic hedging when a design choice is bad.

---

## 3. Tech stack and the reasons

| Layer | Choice | Why |
|---|---|---|
| Recording | OBS Studio | Free, supports per-track audio recording, available via Homebrew Cask. Reliable. |
| System audio capture | ScreenCaptureKit (preferred) or BlackHole 2ch (fallback) | ScreenCaptureKit is native on Ventura+ and needs no third-party kext. BlackHole is the standard fallback. |
| Audio extraction | ffmpeg | Universal. Splits 2-track `.mkv` into separate WAVs in one command. |
| STT | WhisperX (Whisper large-v3) | WhisperX wraps faster-whisper + pyannote diarization + word-level alignment in one library. Runs on CPU on Apple Silicon (no CTranslate2 MPS yet) but with int8 quantization is plenty fast on M3 Max. |
| Diarization | pyannote.audio (speaker-diarization-3.1) via WhisperX | Industry standard, free with HuggingFace account. |
| File watching | watchdog (Python) | Standard, reliable, cross-platform. |
| Auto-start | macOS launchd LaunchAgent | Native, no dependencies. Survives reboots. |
| LLM summary | Ollama + qwen2.5:14b | Free, runs locally, 9GB on disk, fits easily in 36GB RAM. Good enough for meeting summaries. |
| Python env | uv | Fast, modern, handles WhisperX's gnarly dependency tree better than pip alone. |

**Alternative considered and rejected**:
- mlx-whisper would be faster on Apple Silicon than WhisperX, but it doesn't bundle alignment + diarization. Not worth the extra code in v1.
- whisper.cpp is also fast but lacks diarization integration.
- pip without uv works but WhisperX has historically had dependency conflicts; uv resolves more cleanly.

---

## 4. Final file layout

```
~/meeting-pipeline/
├── meeting_pipeline.py
├── README.md
├── context.md                   (this doc)
├── pyproject.toml or requirements.txt
├── .venv/                       (created by uv)
└── logs/
    ├── pipeline.out
    └── pipeline.err

~/Library/LaunchAgents/
└── com.flash.meetingpipeline.plist

~/Movies/                        (the watched folder)
├── meeting_2026-05-23.mkv
└── meeting_2026-05-23_processed/
    ├── transcript.md
    └── summary.md
```

---

## 5. CLI surface

```
# One-shot (process a single file)
python meeting_pipeline.py /path/to/recording.mkv

# Watch a folder (the LaunchAgent runs this)
python meeting_pipeline.py --watch ~/Movies

# Skip summary step (just transcript)
python meeting_pipeline.py recording.mkv --no-summary
```

Required env var: `HF_TOKEN` (HuggingFace token for pyannote model download). The script should fail fast with a clear error if it's missing.

---

## 6. Output formats

**`transcript.md`** - chronological, grouped by speaker turn:

```markdown
# Transcript: meeting_2026-05-23

**Me** _[00:00:03]_

Hey, thanks for jumping on. I wanted to walk through the CRAFT results...

**SPEAKER_00** _[00:00:42]_

Right, so the verifier agent, how are you handling the OpenSCAD compilation errors?

**Me** _[00:00:51]_

Good question. We have a repair loop that catches them and...
```

**`summary.md`** - structured markdown with these exact sections:

```markdown
## Overview
3-5 sentence description.

## Key Decisions
- bullet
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

## 7. Implementation phases

Build v1 fully. v2 is a stretch goal worth mentioning in the README. v3 is parked.

**v1 (deliver this)**
- One-shot mode + watch mode in a single script
- ffmpeg track extraction with fallback to single-track mode if the recording only has 1 audio stream (treat the whole thing as a diarized mixed track)
- WhisperX transcription + alignment + diarization
- Chronological merge
- Ollama summary call
- LaunchAgent plist template + install instructions in the README
- HF_TOKEN check with helpful error
- Graceful handling of partial failures (e.g. Ollama not running -> still produce transcript, log the summary failure)
- Cleanup of intermediate `.wav` files after processing

**v2 (document but don't build unless asked)**
- Voice enrollment: `--enroll <name> <audio_clip>` adds a known speaker. The pipeline matches new diarized segments against the enrolled embeddings using pyannote's speaker recognition. Replaces "SPEAKER_00" with "Adarsh" etc. automatically.
- Store enrollments in `~/meeting-pipeline/known_speakers/` as pickled embeddings + name mapping.

**v3 (parked, mention as future option)**
- Claude API summary instead of local Ollama. Better quality, costs ~$0.01-0.05 per meeting. Make it a `--summary-backend [ollama|claude]` flag.

---

## 8. Things to get right that the draft script may not nail

- **File stability detection**: when watchdog fires `on_created`, the file is still being written by OBS. The script must wait until file size hasn't grown for ~30s before processing. The draft does this, verify it works.
- **Model load order**: load Whisper, transcribe, free it, then load align model, free it, then load diarize model, free it. Don't hold all three in memory at once. The draft does this with `gc.collect()`, keep that pattern.
- **Long meetings**: 2+ hour meetings may exceed Qwen 2.5's effective context for summarization. Cap `num_ctx` at 32768 (the draft does this) but consider chunked summarization if transcripts get bigger. Probably not needed for v1.
- **Two-track vs one-track input**: handle both. If the user forgets to enable Track 2 in OBS, the script should still produce a usable (if un-personalized) transcript.
- **Speaker count hints**: pyannote does better when given a hint. Consider adding `--num-speakers N` flag for cases where the user knows. Default to auto-detect.
- **macOS Screen Recording permission**: OBS needs this granted in System Settings -> Privacy. Mention in README troubleshooting.
- **First-run model downloads**: large-v3 (~3GB), pyannote (~100MB), and the alignment model (~1GB) download on first use. Warn the user this'll take a minute.

---

## 9. Testing checklist

Before declaring done, run these:

- [ ] Record a 2-minute test meeting in OBS with the user talking and a YouTube video playing for "the other speaker". Verify both speakers appear in transcript.md with correct labels.
- [ ] Verify summary.md has all five sections and isn't hallucinating attendees.
- [ ] Stop the Ollama daemon, run the pipeline, verify transcript still gets produced and the summary step fails gracefully.
- [ ] Delete the LaunchAgent plist, reload, verify watch mode actually catches a new file dropped into `~/Movies`.
- [ ] Run with `HF_TOKEN` unset, verify the error message points to the right HuggingFace URL.
- [ ] Process a 1-hour recording, time it, document the runtime in the README (expect 15-20 min on M3 Max).

---

## 10. What you have to start from

Two files alongside this one:

- `meeting_pipeline.py` - working draft of the script. Handles one-shot and watch mode, all the core logic. Treat as a starting point. The structure is reasonable but you should refactor anywhere it's unclear or buggy.
- `README.md` - draft setup guide. Has BlackHole/ScreenCaptureKit options, OBS config, uv setup, HF token, Ollama, LaunchAgent plist template, troubleshooting, customization knobs. Update to match whatever you end up building.

If anything in the draft conflicts with this context doc, the context doc wins. The draft was written before the requirements were fully nailed down.

---

## 11. Deliverables expected

When you're done, the user should be able to:

1. `cd ~/meeting-pipeline && cat README.md` and have everything they need to set up.
2. Run one setup pass and have a working pipeline.
3. Hit record in OBS at the start of any meeting and stop at the end.
4. Walk away. The pipeline produces transcript + summary automatically within ~20 min for a 1-hour meeting.

Build it.
