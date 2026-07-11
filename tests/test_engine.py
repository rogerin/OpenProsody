import os
import stat
from importlib.util import find_spec
from pathlib import Path


class _FakeModel:
    sampling_rate = 24_000

    def __init__(self) -> None:
        self.prompt_calls: list[dict] = []
        self.generate_calls: list[dict] = []

    def create_voice_clone_prompt(self, **kwargs):
        self.prompt_calls.append(kwargs)
        return {"voice": "cached-prompt"}

    def generate(self, **kwargs):
        self.generate_calls.append(kwargs)
        return [[0.0, 0.1, -0.1]]


def test_reuses_voice_prompt_and_generates_portuguese_without_fake_accent(tmp_path) -> None:
    try:
        spec = find_spec("myvoice.engine")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the OmniVoice engine adapter must exist"

    from myvoice.engine import OmniVoiceEngine, SynthesisInput

    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"reference")
    model = _FakeModel()
    load_calls: list[tuple[str, str]] = []
    write_calls: list[tuple[Path, object, int]] = []
    progress_messages: list[str] = []

    def load_model(model_id: str, device: str):
        load_calls.append((model_id, device))
        return model

    def write_audio(path: Path, audio, sample_rate: int) -> None:
        write_calls.append((path, audio, sample_rate))
        path.write_bytes(b"RIFF-result")

    engine = OmniVoiceEngine(
        model_id="k2-fsa/OmniVoice",
        device="cpu",
        model_loader=load_model,
        audio_writer=write_audio,
    )
    request = SynthesisInput(
        voice_id="voice-1",
        reference_path=reference,
        reference_text="Oxente, o dia amanheceu bonito.",
        text="Tô chegando agora.",
        speed=1.05,
        steps=16,
        progress=progress_messages.append,
    )

    engine.synthesize(request, tmp_path / "first.wav")
    engine.synthesize(request, tmp_path / "second.wav")

    assert load_calls == [("k2-fsa/OmniVoice", "cpu")]
    assert len(model.prompt_calls) == 1
    assert model.prompt_calls[0] == {
        "ref_audio": str(reference),
        "ref_text": "Oxente, o dia amanheceu bonito.",
    }
    assert len(model.generate_calls) == 2
    assert model.generate_calls[0]["language"] == "pt"
    assert model.generate_calls[0]["voice_clone_prompt"] == {"voice": "cached-prompt"}
    assert model.generate_calls[0]["num_step"] == 16
    assert model.generate_calls[0]["speed"] == 1.05
    assert "instruct" not in model.generate_calls[0]
    assert [call[2] for call in write_calls] == [24_000, 24_000]
    assert (tmp_path / "first.wav").read_bytes() == b"RIFF-result"
    assert (
        "Carregando o modelo local. Na primeira vez, o checkpoint pode ser baixado agora."
        in progress_messages
    )
    assert "Gerando a fala com a voz clonada." in progress_messages
    assert "Usando o modelo que já está carregado nesta sessão." in progress_messages
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "first.wav").stat().st_mode) == 0o600
