#!/usr/bin/env python3
"""
meeting_pipeline.py

Local, zero-cost meeting transcription + summarization pipeline.

Flow:
  recording.mkv (2 audio tracks from OBS)
    -> ffmpeg splits into mic.wav and system.wav (16kHz mono)
    -> WhisperX transcribes the mic track (labeled "Me")
    -> WhisperX + pyannote transcribes and diarizes the system track
    -> segments merged chronologically into transcript.md
    -> transcript handed to Ollama (qwen2.5:14b) for summary.md

Modes:
  python meeting_pipeline.py recording.mkv         # one-shot
  python meeting_pipeline.py --watch ~/Movies      # watch a folder forever
  python meeting_pipeline.py recording.mkv --no-summary

Required env: HF_TOKEN (HuggingFace token, accepted terms for pyannote/speaker-diarization-3.1).
"""

from __future__ import annotations

import argparse
import gc
import inspect
import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Third-party imports are deferred (inside functions) so that --help and the
# HF_TOKEN check work even on a fresh checkout where deps aren't installed yet.

LOG = logging.getLogger("meeting_pipeline")

# Defaults. Override on the CLI if you want.
WHISPER_MODEL = "large-v3"
WHISPER_COMPUTE_TYPE = "int8"   # CPU-friendly on Apple Silicon
WHISPER_BATCH_SIZE = 16
WHISPER_LANGUAGE = "en"
DIARIZATION_MODEL = "pyannote/speaker-diarization-community-1"   # newer WhisperX
                                                                # defaults here.
                                                                # Accept terms at
                                                                # huggingface.co/
                                                                # pyannote/speaker-
                                                                # diarization-
                                                                # community-1
OLLAMA_MODEL = "qwen2.5:14b"
OLLAMA_NUM_CTX = 32768
STABILITY_WAIT_S = 30           # how long a new file must stop growing before we touch it
STABILITY_POLL_S = 5
WATCHED_SUFFIXES = {".mkv", ".mp4", ".mov", ".m4a", ".wav", ".mp3", ".aac", ".flac"}

HF_TOKEN_HELP = (
    "HF_TOKEN is not set. The pipeline needs a HuggingFace token with access to "
    "pyannote/speaker-diarization-3.1. Steps:\n"
    "  1. Create a token at https://huggingface.co/settings/tokens\n"
    "  2. Accept the model terms at https://huggingface.co/pyannote/speaker-diarization-3.1\n"
    "  3. Also accept https://huggingface.co/pyannote/segmentation-3.0\n"
    "  4. export HF_TOKEN=hf_xxx  (or set it in the LaunchAgent plist)"
)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Segment:
    """A single speaker turn in the merged transcript."""
    start: float           # seconds from recording start
    end: float
    speaker: str           # "Me" or "SPEAKER_00" etc.
    text: str


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def fmt_timestamp(seconds: float) -> str:
    """Format seconds as HH:MM:SS."""
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def require_hf_token() -> str:
    token = os.environ.get("HF_TOKEN", "").strip()
    if not token:
        LOG.error(HF_TOKEN_HELP)
        sys.exit(2)
    return token


def require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        LOG.error("ffmpeg / ffprobe not found on PATH. Install with: brew install ffmpeg")
        sys.exit(2)


def count_audio_tracks(media_path: Path) -> int:
    """Return the number of audio streams in a media file."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "csv=p=0",
        str(media_path),
    ]
    try:
        out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    except subprocess.CalledProcessError as e:
        LOG.error("ffprobe failed on %s: %s", media_path, e.stderr.strip())
        raise
    return len([line for line in out.splitlines() if line.strip()])


def extract_track(media_path: Path, track_index: int, out_wav: Path) -> None:
    """Pull a single audio stream out as a 16kHz mono WAV."""
    cmd = [
        "ffmpeg", "-y", "-i", str(media_path),
        "-map", f"0:a:{track_index}",
        "-ac", "1",
        "-ar", "16000",
        "-vn",
        str(out_wav),
    ]
    LOG.info("ffmpeg extract track %d -> %s", track_index, out_wav.name)
    subprocess.run(cmd, check=True, capture_output=True)


# ---------------------------------------------------------------------------
# WhisperX wrappers
# ---------------------------------------------------------------------------

def transcribe_track(wav_path: Path, *, diarize: bool, hf_token: str,
                     num_speakers: int | None = None) -> list[Segment]:
    """
    Run WhisperX on a single WAV. Returns a list of Segment.

    If diarize is False, every segment is labeled "Me" (used for the mic track).
    If diarize is True, segments come back labeled SPEAKER_00, SPEAKER_01, ... .
    """
    import whisperx  # local import; lazy load

    device = "cpu"   # CTranslate2 has no MPS backend yet
    LOG.info("[%s] loading Whisper %s (compute_type=%s)",
             wav_path.name, WHISPER_MODEL, WHISPER_COMPUTE_TYPE)
    model = whisperx.load_model(
        WHISPER_MODEL,
        device,
        compute_type=WHISPER_COMPUTE_TYPE,
        language=WHISPER_LANGUAGE,
    )

    LOG.info("[%s] transcribing", wav_path.name)
    audio = whisperx.load_audio(str(wav_path))
    result = model.transcribe(audio, batch_size=WHISPER_BATCH_SIZE, language=WHISPER_LANGUAGE)

    del model
    gc.collect()

    LOG.info("[%s] aligning words", wav_path.name)
    align_model, align_metadata = whisperx.load_align_model(
        language_code=result.get("language", WHISPER_LANGUAGE),
        device=device,
    )
    result = whisperx.align(
        result["segments"],
        align_model,
        align_metadata,
        audio,
        device,
        return_char_alignments=False,
    )

    del align_model
    gc.collect()

    if diarize:
        LOG.info("[%s] diarizing", wav_path.name)
        # WhisperX has shuffled DiarizationPipeline's location and renamed the
        # auth-token kwarg across versions. Probe what this install accepts.
        try:
            DiarizationPipeline = whisperx.DiarizationPipeline  # type: ignore[attr-defined]
        except AttributeError:
            from whisperx.diarize import DiarizationPipeline  # type: ignore

        params = inspect.signature(DiarizationPipeline.__init__).parameters
        init_kwargs: dict = {"device": device}
        # Force a specific diarization model. Newer WhisperX defaults to
        # community-1 which is separately gated.
        if "model_name" in params:
            init_kwargs["model_name"] = DIARIZATION_MODEL
        for token_kwarg in ("use_auth_token", "token", "auth_token", "hf_token"):
            if token_kwarg in params:
                init_kwargs[token_kwarg] = hf_token
                break
        # Make sure the env var is set too. Some newer versions pick it up
        # directly from there instead of via a constructor kwarg.
        os.environ.setdefault("HF_TOKEN", hf_token)
        os.environ.setdefault("HUGGINGFACE_HUB_TOKEN", hf_token)

        diarize_model = DiarizationPipeline(**init_kwargs)

        call_kwargs: dict = {}
        if num_speakers is not None:
            call_kwargs["num_speakers"] = num_speakers
        diarize_segments = diarize_model(audio, **call_kwargs)

        result = whisperx.assign_word_speakers(diarize_segments, result)

        del diarize_model
        gc.collect()

    segments: list[Segment] = []
    for seg in result.get("segments", []):
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        if diarize:
            speaker = seg.get("speaker") or "SPEAKER_??"
        else:
            speaker = "Me"
        segments.append(Segment(
            start=float(seg.get("start", 0.0)),
            end=float(seg.get("end", 0.0)),
            speaker=speaker,
            text=text,
        ))
    return segments


# ---------------------------------------------------------------------------
# Merge + render
# ---------------------------------------------------------------------------

def merge_segments(*tracks: Iterable[Segment]) -> list[Segment]:
    merged: list[Segment] = []
    for t in tracks:
        merged.extend(t)
    merged.sort(key=lambda s: s.start)
    return merged


def render_transcript(segments: list[Segment], title: str) -> str:
    """
    Group consecutive segments by the same speaker into a single turn.
    Output is the markdown format from the spec.
    """
    lines: list[str] = [f"# Transcript: {title}", ""]
    cur_speaker: str | None = None
    cur_start: float = 0.0
    cur_text: list[str] = []

    def flush() -> None:
        if cur_speaker is None:
            return
        lines.append(f"**{cur_speaker}** _[{fmt_timestamp(cur_start)}]_")
        lines.append("")
        lines.append(" ".join(cur_text).strip())
        lines.append("")

    for seg in segments:
        if seg.speaker != cur_speaker:
            flush()
            cur_speaker = seg.speaker
            cur_start = seg.start
            cur_text = [seg.text]
        else:
            cur_text.append(seg.text)
    flush()
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

SUMMARY_PROMPT = """You are summarizing a meeting transcript. The speaker labeled "Me" is the user. Other speakers are labeled SPEAKER_00, SPEAKER_01, etc. (real names if you can infer them confidently from context, otherwise keep the SPEAKER_ labels).

Produce a markdown summary with exactly these sections and headers, in this order:

## Overview
3 to 5 sentences describing what the meeting was about and how it went. No filler.

## Key Decisions
Bullet list of concrete decisions made. If none, write "None".

## Action Items
Bullet list in the form "- [Owner]: action". Use "Me" for the user. If none, write "None".

## Open Questions / Follow-ups
Bullet list of unresolved questions or topics flagged for later. If none, write "None".

## Notable Quotes
Up to 3 short, verbatim quotes from the transcript that capture the meeting's tone or key points. Format each as: - "quote" - Speaker

Rules:
- Do not invent attendees, decisions, or quotes that are not in the transcript.
- Do not use em dashes anywhere. Use hyphens or commas instead.
- Keep it concise and copy-paste ready.

Transcript:
---
{transcript}
---
"""


def generate_summary(transcript_md: str) -> str:
    """Ask the local Ollama daemon for a summary. Raises on failure."""
    import ollama  # lazy

    prompt = SUMMARY_PROMPT.format(transcript=transcript_md)
    LOG.info("calling Ollama (%s, num_ctx=%d)", OLLAMA_MODEL, OLLAMA_NUM_CTX)
    response = ollama.chat(
        model=OLLAMA_MODEL,
        messages=[{"role": "user", "content": prompt}],
        options={"num_ctx": OLLAMA_NUM_CTX, "temperature": 0.2},
    )
    content = response.get("message", {}).get("content", "").strip()
    if not content:
        raise RuntimeError("Ollama returned an empty summary")
    # Belt-and-braces em-dash filter in case the model slipped one in.
    content = content.replace("—", "-").replace("–", "-")
    return content + ("\n" if not content.endswith("\n") else "")


# ---------------------------------------------------------------------------
# Pipeline driver
# ---------------------------------------------------------------------------

def wait_until_stable(path: Path, *, idle_s: int = STABILITY_WAIT_S,
                      poll_s: int = STABILITY_POLL_S) -> None:
    """Block until path's size hasn't changed for idle_s seconds."""
    LOG.info("waiting for %s to stop growing (idle=%ds)", path.name, idle_s)
    last_size = -1
    stable_for = 0
    while True:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            time.sleep(poll_s)
            continue
        if size == last_size:
            stable_for += poll_s
            if stable_for >= idle_s:
                return
        else:
            stable_for = 0
            last_size = size
        time.sleep(poll_s)


def process_file(media_path: Path, *, do_summary: bool = True,
                 num_speakers: int | None = None,
                 keep_wavs: bool = False) -> Path:
    """
    Run the full pipeline on one media file. Returns the output directory.

    Steps: extract audio tracks -> transcribe (and diarize) -> merge -> write transcript.md
    -> Ollama summary -> write summary.md -> clean up WAVs.
    """
    require_ffmpeg()
    hf_token = require_hf_token()

    media_path = media_path.resolve()
    if not media_path.exists():
        raise FileNotFoundError(media_path)

    out_dir = media_path.parent / f"{media_path.stem}_processed"
    out_dir.mkdir(exist_ok=True)
    LOG.info("processing %s -> %s", media_path.name, out_dir)

    # 1. Split tracks.
    n_tracks = count_audio_tracks(media_path)
    LOG.info("found %d audio track(s)", n_tracks)

    mic_wav = out_dir / "_mic.wav"
    sys_wav = out_dir / "_system.wav"

    mic_segments: list[Segment] = []
    sys_segments: list[Segment] = []

    if n_tracks >= 2:
        extract_track(media_path, 0, mic_wav)
        extract_track(media_path, 1, sys_wav)

        # 2a. Mic track: transcribe only, no diarization (everything is "Me").
        mic_segments = transcribe_track(mic_wav, diarize=False, hf_token=hf_token)

        # 2b. System track: transcribe + diarize.
        sys_segments = transcribe_track(
            sys_wav, diarize=True, hf_token=hf_token, num_speakers=num_speakers,
        )
    else:
        LOG.warning(
            "single-track recording detected. Cannot separate user from others. "
            "Treating the whole file as a diarized mixed track."
        )
        extract_track(media_path, 0, sys_wav)
        sys_segments = transcribe_track(
            sys_wav, diarize=True, hf_token=hf_token, num_speakers=num_speakers,
        )

    # 3. Merge + render.
    all_segments = merge_segments(mic_segments, sys_segments)
    if not all_segments:
        LOG.warning("no transcribed segments. Writing an empty transcript.")
    transcript_md = render_transcript(all_segments, title=media_path.stem)
    transcript_path = out_dir / "transcript.md"
    transcript_path.write_text(transcript_md, encoding="utf-8")
    LOG.info("wrote %s (%d segments)", transcript_path, len(all_segments))

    # 4. Summary.
    if do_summary:
        try:
            summary_md = generate_summary(transcript_md)
            (out_dir / "summary.md").write_text(summary_md, encoding="utf-8")
            LOG.info("wrote %s", out_dir / "summary.md")
        except Exception as e:
            LOG.error("summary step failed (transcript is still available): %s", e)
            LOG.error("is the Ollama daemon running? Try: ollama serve  and  ollama pull %s",
                      OLLAMA_MODEL)

    # 5. Clean up WAVs (unless the user asked to keep them).
    if not keep_wavs:
        for wav in (mic_wav, sys_wav):
            try:
                wav.unlink(missing_ok=True)
            except Exception:
                pass
    else:
        LOG.info("keeping intermediate WAVs: %s, %s", mic_wav.name, sys_wav.name)

    return out_dir


# ---------------------------------------------------------------------------
# Watch mode
# ---------------------------------------------------------------------------

def watch_folder(folder: Path, *, do_summary: bool, num_speakers: int | None,
                 keep_wavs: bool = False) -> None:
    """Run forever. Process any new recording dropped into folder."""
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    LOG.info("watching %s for new recordings", folder)

    in_flight: set[Path] = set()

    def handle(path: Path) -> None:
        if path in in_flight:
            return
        if path.suffix.lower() not in WATCHED_SUFFIXES:
            return
        # Skip files that came from our own processing.
        if "_processed" in path.parts:
            return
        in_flight.add(path)
        try:
            wait_until_stable(path)
            process_file(path, do_summary=do_summary, num_speakers=num_speakers,
                         keep_wavs=keep_wavs)
        except Exception as e:
            LOG.exception("failed to process %s: %s", path, e)
        finally:
            in_flight.discard(path)

    class Handler(FileSystemEventHandler):
        def on_created(self, event):
            if event.is_directory:
                return
            handle(Path(event.src_path))

        def on_moved(self, event):
            if event.is_directory:
                return
            handle(Path(event.dest_path))

    observer = Observer()
    observer.schedule(Handler(), str(folder), recursive=False)
    observer.start()
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        LOG.info("shutting down watcher")
    finally:
        observer.stop()
        observer.join()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="meeting_pipeline",
        description="Local meeting transcription + summary pipeline.",
    )
    p.add_argument("path", nargs="?", help="Recording file (one-shot mode).")
    p.add_argument("--watch", metavar="FOLDER",
                   help="Watch a folder for new recordings instead of one-shot.")
    p.add_argument("--no-summary", action="store_true",
                   help="Skip the Ollama summary step. Transcript only.")
    p.add_argument("--num-speakers", type=int, default=None,
                   help="Hint pyannote with the expected number of speakers on the system track.")
    p.add_argument("--keep-wavs", action="store_true",
                   help="Keep the intermediate _mic.wav and _system.wav files for inspection.")
    p.add_argument("--log-level", default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if args.watch and args.path:
        LOG.error("Pass either a file or --watch FOLDER, not both.")
        return 2
    if not args.watch and not args.path:
        build_parser().print_help()
        return 2

    do_summary = not args.no_summary

    if args.watch:
        watch_folder(Path(args.watch).expanduser(),
                     do_summary=do_summary, num_speakers=args.num_speakers,
                     keep_wavs=args.keep_wavs)
        return 0

    process_file(Path(args.path).expanduser(),
                 do_summary=do_summary, num_speakers=args.num_speakers,
                 keep_wavs=args.keep_wavs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
