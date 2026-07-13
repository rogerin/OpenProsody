import base64
import hashlib
import json
import os
import subprocess
import wave
from pathlib import Path

import pytest


def _run(command: list[str]) -> None:
    subprocess.run(command, check=True, capture_output=True, timeout=30)


def _image_bytes(tmp_path: Path, *, codec: str = "png", size: str = "256x256") -> bytes:
    if codec == "webp" and size == "256x256":
        return base64.b64decode(
            "UklGRsIAAABXRUJQVlA4ILYAAADwEACdASoAAQABPpFIoU0lpCMiICgAsBIJaW7hdrEbQAoM"
            "dOQ99snIe+2TkPfbJyHvtk5D32ych77ZOQ99snIe+2TkPfbJyHvtk5D32ych77ZOQ99snIe"
            "+2TkPfbJyHvtk5D32ych77ZOQ99snIe+2TkPfbJyHvtk5D32ych77ZOQ99snIe+2TkPfbJy"
            "HvtWAA/v+cIL//9zgf/7OB//s4H8df/4dubIt5LqT7d+BAAAAAAAAAAA=="
        )
    suffix = "jpg" if codec == "mjpeg" else codec
    path = tmp_path / f"source.{suffix}"
    _run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:s={size}",
            "-frames:v",
            "1",
            "-c:v",
            codec,
            "-y",
            str(path),
        ]
    )
    return path.read_bytes()


def _audio_bytes(tmp_path: Path, *, duration: float = 1.2, suffix: str = ".wav") -> bytes:
    path = tmp_path / f"source{suffix}"
    _run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100",
            "-t",
            str(duration),
            "-y",
            str(path),
        ]
    )
    return path.read_bytes()


def _avi_mjpeg_bytes(tmp_path: Path) -> bytes:
    path = tmp_path / "video.avi"
    _run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=256x256",
            "-t",
            "0.2",
            "-c:v",
            "mjpeg",
            "-y",
            str(path),
        ]
    )
    return path.read_bytes()


@pytest.mark.parametrize("codec", ["png", "mjpeg", "webp"])
def test_prepares_real_supported_image_without_trusting_filename(tmp_path, codec) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor

    destination = tmp_path / "private" / "avatar.png"
    prepared = AvatarMediaProcessor().prepare_image(
        content=_image_bytes(tmp_path, codec=codec),
        original_filename="disguised.txt",
        destination=destination,
    )

    assert prepared.path == destination
    assert prepared.mime_type == "image/png"
    assert prepared.width == 256
    assert prepared.height == 256
    assert prepared.size_bytes == destination.stat().st_size
    assert len(prepared.sha256) == 64
    assert destination.read_bytes().startswith(b"\x89PNG")
    if os.name == "posix":
        assert destination.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("content", "filename", "message"),
    [(b"not an image", "portrait.png", "imagem"), (b"", "portrait.jpg", "vazio")],
)
def test_rejects_corrupt_empty_or_spoofed_image_and_cleans_temporaries(
    tmp_path, content, filename, message
) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor, AvatarMediaValidationError

    destination = tmp_path / "private" / "avatar.png"
    with pytest.raises(AvatarMediaValidationError, match=message):
        AvatarMediaProcessor().prepare_image(
            content=content,
            original_filename=filename,
            destination=destination,
        )

    assert not destination.exists()
    assert not list(destination.parent.glob("avatar-upload-*"))
    assert not list(destination.parent.glob("avatar-prepared-*"))


def test_rejects_image_byte_and_dimension_limits(tmp_path) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor, AvatarMediaValidationError

    image = _image_bytes(tmp_path, size="255x256")
    with pytest.raises(AvatarMediaValidationError, match="dimensões"):
        AvatarMediaProcessor(max_image_bytes=len(image) + 1).prepare_image(
            content=image,
            original_filename="small.png",
            destination=tmp_path / "small.png",
        )
    with pytest.raises(AvatarMediaValidationError, match="limite"):
        AvatarMediaProcessor(max_image_bytes=len(image) - 1).prepare_image(
            content=image,
            original_filename="small.png",
            destination=tmp_path / "too-large.png",
        )


def test_rejects_mjpeg_video_container_disguised_as_static_jpeg(tmp_path) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor, AvatarMediaValidationError

    destination = tmp_path / "private" / "avatar.png"
    with pytest.raises(AvatarMediaValidationError, match="Formato real"):
        AvatarMediaProcessor().prepare_image(
            content=_avi_mjpeg_bytes(tmp_path),
            original_filename="portrait.jpg",
            destination=destination,
        )

    assert not destination.exists()
    assert not list(destination.parent.glob("avatar-upload-*"))


def test_prepares_audio_as_private_mono_16khz_pcm_wav(tmp_path) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor

    destination = tmp_path / "private" / "speech.wav"
    prepared = AvatarMediaProcessor(max_audio_duration_seconds=2).prepare_audio(
        content=_audio_bytes(tmp_path),
        original_filename="speech.wav",
        destination=destination,
    )

    with wave.open(str(destination), "rb") as stream:
        assert stream.getnchannels() == 1
        assert stream.getframerate() == 16_000
        assert stream.getsampwidth() == 2
    assert prepared.sample_rate == 16_000
    assert prepared.channels == 1
    assert prepared.duration_seconds == pytest.approx(1.2, abs=0.03)
    assert prepared.size_bytes == destination.stat().st_size
    assert len(prepared.sha256) == 64
    if os.name == "posix":
        assert destination.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(("duration", "message"), [(0.4, "1"), (2.0, "1")])
def test_rejects_audio_outside_duration_bounds_and_cleans_temporaries(
    tmp_path, duration, message
) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor, AvatarMediaValidationError

    destination = tmp_path / "private" / "speech.wav"
    maximum = 1.5
    with pytest.raises(AvatarMediaValidationError, match=message):
        AvatarMediaProcessor(max_audio_duration_seconds=maximum).prepare_audio(
            content=_audio_bytes(tmp_path, duration=duration),
            original_filename="speech.wav",
            destination=destination,
        )

    assert not destination.exists()
    assert not list(destination.parent.glob("avatar-upload-*"))
    assert not list(destination.parent.glob("avatar-prepared-*"))


def test_rejects_audio_spoof_unsupported_extension_and_byte_limit(tmp_path) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor, AvatarMediaValidationError

    processor = AvatarMediaProcessor(max_audio_bytes=10)
    with pytest.raises(AvatarMediaValidationError, match="Formato"):
        processor.prepare_audio(
            content=b"something",
            original_filename="speech.exe",
            destination=tmp_path / "speech.wav",
        )
    with pytest.raises(AvatarMediaValidationError, match="limite"):
        processor.prepare_audio(
            content=b"x" * 11,
            original_filename="speech.wav",
            destination=tmp_path / "speech.wav",
        )
    with pytest.raises(AvatarMediaValidationError, match="áudio"):
        AvatarMediaProcessor().prepare_audio(
            content=b"not audio",
            original_filename="speech.wav",
            destination=tmp_path / "speech.wav",
        )


def test_normalized_image_is_readable_by_ffprobe(tmp_path) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor

    destination = tmp_path / "avatar.png"
    AvatarMediaProcessor().prepare_image(
        content=_image_bytes(tmp_path),
        original_filename="avatar.png",
        destination=destination,
    )
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height",
            "-of",
            "json",
            str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    stream = json.loads(result.stdout)["streams"][0]
    assert stream == {"codec_name": "png", "width": 256, "height": 256}


def test_untrusted_media_commands_explicitly_restrict_input_protocols(
    tmp_path, monkeypatch
) -> None:
    import myvoice.avatar.media as avatar_media

    image = _image_bytes(tmp_path)
    audio = _audio_bytes(tmp_path)
    commands: list[list[str]] = []
    actual_run = subprocess.run

    def recording_run(command, **kwargs):
        commands.append(command)
        return actual_run(command, **kwargs)

    monkeypatch.setattr(avatar_media.subprocess, "run", recording_run)
    processor = avatar_media.AvatarMediaProcessor(max_audio_duration_seconds=2)
    processor.prepare_image(
        content=image,
        original_filename="image.png",
        destination=tmp_path / "private" / "image.png",
    )
    processor.prepare_audio(
        content=audio,
        original_filename="audio.wav",
        destination=tmp_path / "private" / "audio.wav",
    )

    assert commands
    for command in commands:
        assert "-protocol_whitelist" in command
        whitelist_index = command.index("-protocol_whitelist")
        assert command[whitelist_index + 1] == "file,pipe"
        input_index = command.index("-i") if "-i" in command else len(command) - 1
        assert whitelist_index < input_index


def test_rejects_playlist_disguised_as_audio_without_opening_referenced_media(tmp_path) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor, AvatarMediaValidationError

    destination = tmp_path / "private" / "audio.wav"
    playlist = b"#EXTM3U\n#EXTINF:10,external\nhttps://example.invalid/audio.wav\n"
    with pytest.raises(AvatarMediaValidationError, match="áudio"):
        AvatarMediaProcessor().prepare_audio(
            content=playlist,
            original_filename="recording.wav",
            destination=destination,
        )

    assert not destination.exists()
    assert not list(destination.parent.glob("avatar-upload-*"))
    assert not list(destination.parent.glob("avatar-prepared-*"))


def test_media_probe_timeout_is_safe_and_cleans_temporary_input(tmp_path, monkeypatch) -> None:
    import myvoice.avatar.media as avatar_media

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("ffprobe", 0.01, stderr=b"sensitive detail")

    monkeypatch.setattr(avatar_media.subprocess, "run", timeout)
    destination = tmp_path / "private" / "image.png"
    with pytest.raises(avatar_media.AvatarMediaValidationError) as error:
        avatar_media.AvatarMediaProcessor(command_timeout_seconds=0.01).prepare_image(
            content=b"some bytes",
            original_filename="image.png",
            destination=destination,
        )

    assert "sensitive" not in str(error.value)
    assert not destination.exists()
    assert not list(destination.parent.glob("avatar-upload-*"))


def test_temporary_writer_removes_partial_file_when_write_raises(tmp_path, monkeypatch) -> None:
    import myvoice.avatar.media as avatar_media

    partial = tmp_path / "avatar-upload-partial.bin"

    class FailingTemporary:
        name = str(partial)

        def __enter__(self):
            return self

        def write(self, _content):
            partial.write_bytes(b"partial-sensitive-upload")
            raise OSError("disk full")

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(
        avatar_media.tempfile, "NamedTemporaryFile", lambda **_kwargs: FailingTemporary()
    )

    with pytest.raises(OSError, match="disk full"):
        avatar_media.AvatarMediaProcessor._write_temporary(
            tmp_path, b"complete upload", "upload", ".bin"
        )

    assert not partial.exists()


def test_media_file_metadata_hashes_as_a_stream(tmp_path, monkeypatch) -> None:
    from myvoice.avatar.media import AvatarMediaProcessor

    media = tmp_path / "normalized.bin"
    media.write_bytes(b"normalized-media")

    def forbidden_read_bytes(_path):
        raise AssertionError("normalized media must be hashed as a stream")

    monkeypatch.setattr(Path, "read_bytes", forbidden_read_bytes)

    size_bytes, sha256 = AvatarMediaProcessor._file_metadata(media)
    assert size_bytes == len(b"normalized-media")
    assert sha256 == hashlib.sha256(b"normalized-media").hexdigest()
