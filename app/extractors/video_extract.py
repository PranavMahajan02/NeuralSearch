"""Video transcript: Whisper reads the video's audio track directly.

faster-whisper decodes the media file itself (PyAV), so the audio is no longer
exported to a temporary WAV first (that export was ~16% of the
video transcription time; the transcripts are the same - docs/perf/RESULTS.md).
The ffmpeg program remains the fallback for a container PyAV cannot read.
"""

import logging
import os
import subprocess
import tempfile

from app.core.timing import span
from app.extractors.audio_extract import extract_audio_text

logger = logging.getLogger("cogniseek.extractors.video")

FFMPEG_TIMEOUT_S = 1800
NO_AUDIO = "does not contain any stream"


def has_audio_track(video_path: str) -> bool:

    import av

    with av.open(video_path) as container:
        return bool(container.streams.audio)


def extract_video_text(video_path: str) -> str:

    try:
        if not has_audio_track(video_path):
            logger.debug("No audio track: %s", os.path.basename(video_path))
            return ""
        return extract_audio_text(video_path)
    except Exception as error:
        logger.debug(
            "direct audio decode failed for %s (%s); using ffmpeg", os.path.basename(video_path), type(error).__name__
        )
        return _via_wav(video_path)


def _via_wav(video_path: str) -> str:

    import imageio_ffmpeg

    with tempfile.TemporaryDirectory(prefix="video-audio-") as tmp:
        audio_path = os.path.join(tmp, "audio.wav")
        # Only local files: a crafted playlist must not make ffmpeg open URLs.
        command = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error"]
        command += ["-protocol_whitelist", "file", "-i", video_path, "-vn", "-ac", "1", "-ar", "16000", audio_path]

        with span("audio_extract"):
            result = subprocess.run(
                command, capture_output=True, text=True, errors="replace", timeout=FFMPEG_TIMEOUT_S, check=False
            )

        if result.returncode != 0:
            if NO_AUDIO in result.stderr:
                return ""
            logger.debug("ffmpeg failed: %s", result.stderr[-500:])
            raise RuntimeError("The video's audio could not be read.")

        return extract_audio_text(audio_path)
