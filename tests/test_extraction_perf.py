"""Phase 7A.5-B2/B3: OCR device selection and direct video transcription."""

import sys
import types

import pytest

from app.core.config import settings

# ---------------------------------------------------------------------------
# OCR device
# ---------------------------------------------------------------------------


def _load_real_model_manager():
    """conftest replaces app.ai.model_manager with a stub; load the real file."""

    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "app" / "ai" / "model_manager.py"
    spec = importlib.util.spec_from_file_location("real_model_manager", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


real_model_manager = _load_real_model_manager()


@pytest.fixture
def fake_torch_paddle(monkeypatch):

    state = {"cuda": True, "paddle_cuda": True}
    torch = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: state["cuda"]), __file__="x")
    paddle = types.SimpleNamespace(is_compiled_with_cuda=lambda: state["paddle_cuda"])
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "paddle", paddle)

    monkeypatch.setattr(real_model_manager, "register_cuda_dll_dirs", lambda: [])
    return state


@pytest.mark.parametrize(
    "setting, cuda, paddle_cuda, expected",
    [
        ("auto", True, True, True),  # CUDA build installed + GPU visible
        ("auto", True, False, False),  # default CPU build of Paddle
        ("auto", False, True, False),  # no GPU
        ("cpu", True, True, False),  # forced CPU
        ("gpu", True, False, False),  # asked for GPU without a CUDA build: falls back, warns
    ],
)
def test_ocr_device_choice(fake_torch_paddle, monkeypatch, setting, cuda, paddle_cuda, expected):

    ocr_uses_gpu = real_model_manager.ocr_uses_gpu

    fake_torch_paddle.update(cuda=cuda, paddle_cuda=paddle_cuda)
    monkeypatch.setattr(settings, "OCR_DEVICE", setting)

    assert ocr_uses_gpu() is expected


# ---------------------------------------------------------------------------
# Video transcript
# ---------------------------------------------------------------------------


def test_video_audio_is_transcribed_directly_without_a_wav_export(monkeypatch):

    import app.extractors.video_extract as video

    seen = []
    monkeypatch.setattr(video, "has_audio_track", lambda path: True)
    monkeypatch.setattr(video, "extract_audio_text", lambda path: seen.append(path) or "spoken words")
    monkeypatch.setattr(video, "_via_wav", lambda path: pytest.fail("no WAV export expected"))

    assert video.extract_video_text("clip.mp4") == "spoken words"
    assert seen == ["clip.mp4"]


def test_a_video_without_audio_has_no_transcript(monkeypatch):

    import app.extractors.video_extract as video

    monkeypatch.setattr(video, "has_audio_track", lambda path: False)
    monkeypatch.setattr(video, "extract_audio_text", lambda path: pytest.fail("nothing to transcribe"))

    assert video.extract_video_text("silent.mp4") == ""


def test_unreadable_container_falls_back_to_ffmpeg(monkeypatch):

    import app.extractors.video_extract as video

    def broken(path):
        raise OSError("PyAV cannot open this container")

    monkeypatch.setattr(video, "has_audio_track", broken)
    monkeypatch.setattr(video, "_via_wav", lambda path: "from the wav")

    assert video.extract_video_text("odd.mkv") == "from the wav"


def _make_video(path, with_audio):

    import subprocess

    import imageio_ffmpeg

    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi"]
    command += ["-i", "color=c=red:s=64x64:d=1"]
    if with_audio:
        command += ["-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-shortest"]
    subprocess.run([*command, str(path)], check=True)


def test_ffmpeg_fallback_exports_real_audio(monkeypatch, tmp_path):

    import wave

    import app.extractors.video_extract as video

    clip = tmp_path / "clip with spaces.mkv"
    _make_video(clip, with_audio=True)
    seen = {}

    def fake_transcribe(path):
        with wave.open(path) as wav:
            seen.update(rate=wav.getframerate(), channels=wav.getnchannels(), seconds=wav.getnframes() / 16000)
        return "spoken words"

    monkeypatch.setattr(video, "extract_audio_text", fake_transcribe)

    assert video._via_wav(str(clip)) == "spoken words"
    assert (seen["rate"], seen["channels"]) == (16000, 1)
    assert seen["seconds"] == pytest.approx(1.0, abs=0.1)


def test_ffmpeg_fallback_without_audio_and_with_a_corrupt_file(monkeypatch, tmp_path):

    import app.extractors.video_extract as video

    monkeypatch.setattr(video, "extract_audio_text", lambda path: pytest.fail("nothing to transcribe"))

    silent = tmp_path / "silent.mkv"
    _make_video(silent, with_audio=False)
    assert video._via_wav(str(silent)) == ""

    corrupt = tmp_path / "corrupt.mkv"
    corrupt.write_bytes(b"not a video" * 100)
    with pytest.raises(RuntimeError, match="could not be read"):
        video._via_wav(str(corrupt))


def test_batched_whisper_is_opt_in(monkeypatch):

    import app.extractors.audio_extract as audio

    class Model:
        def transcribe(self, path, **kwargs):
            assert "batch_size" not in kwargs and kwargs["vad_filter"] is True
            return [types.SimpleNamespace(text=" hello")], None

    monkeypatch.setattr(audio.model_manager, "whisper_model", Model())
    monkeypatch.setattr(settings, "WHISPER_BATCH_SIZE", 0)

    assert audio.extract_audio_text("a.wav") == "hello"


@pytest.mark.parametrize("serialize, on_gpu, shared", [(True, True, True), (True, False, False), (False, True, False)])
def test_gpu_models_share_one_lock(monkeypatch, serialize, on_gpu, shared):

    manager = real_model_manager.ModelManager()
    monkeypatch.setattr(settings, "GPU_SERIALIZE", serialize)
    manager._device = "cuda" if on_gpu else "cpu"
    manager._ocr_on_gpu = on_gpu

    locks = {manager.semantic_lock, manager.clip_lock, manager.whisper_lock, manager.ocr_lock}

    assert (len(locks) == 1) is shared
    if not shared:
        assert len(locks) == 4
