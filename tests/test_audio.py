import io
import math
import struct
import wave
from importlib.util import find_spec


def _wav_bytes(*, duration: float, sample_rate: int = 16_000) -> bytes:
    output = io.BytesIO()
    frame_count = int(duration * sample_rate)
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        frames = bytearray()
        for index in range(frame_count):
            sample = int(8_000 * math.sin(2 * math.pi * 220 * index / sample_rate))
            frames.extend(struct.pack("<h", sample))
        audio.writeframes(bytes(frames))
    return output.getvalue()


def test_converts_reference_audio_to_mono_24khz_wav(tmp_path) -> None:
    try:
        spec = find_spec("myvoice.audio")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the audio preparation module must exist"

    from myvoice.audio import AudioProcessor

    destination = tmp_path / "voice" / "reference.wav"
    processor = AudioProcessor(min_duration=3, max_duration=20, max_upload_bytes=5_000_000)
    result = processor.prepare(
        content=_wav_bytes(duration=4),
        original_filename="minha-voz.wav",
        destination=destination,
    )

    assert result.path == destination
    assert 3.95 <= result.duration_seconds <= 4.05
    assert len(result.sha256) == 64
    with wave.open(str(destination), "rb") as prepared:
        assert prepared.getnchannels() == 1
        assert prepared.getframerate() == 24_000
        assert prepared.getsampwidth() == 2


def test_bounds_ffmpeg_decoding_before_a_compressed_upload_can_expand(
    tmp_path, monkeypatch
) -> None:
    from myvoice.audio import AudioProcessor

    command: list[str] = []

    def fake_run(args, **_kwargs):
        command.extend(args)

    monkeypatch.setattr("myvoice.audio.subprocess.run", fake_run)
    processor = AudioProcessor(min_duration=3, max_duration=20, max_upload_bytes=5_000_000)

    processor._convert(tmp_path / "input.mp3", tmp_path / "output.wav")

    assert "-nostdin" in command
    assert "-t" in command
    assert float(command[command.index("-t") + 1]) > 20
    assert "-threads" in command
