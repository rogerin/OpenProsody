from importlib.util import find_spec


def test_exposes_all_nine_northeastern_states() -> None:
    try:
        spec = find_spec("myvoice.regional")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the regional module must exist"

    from myvoice.regional import NORTHEAST_STATES

    assert NORTHEAST_STATES == {
        "AL": "Alagoas",
        "BA": "Bahia",
        "CE": "Ceará",
        "MA": "Maranhão",
        "PB": "Paraíba",
        "PE": "Pernambuco",
        "PI": "Piauí",
        "RN": "Rio Grande do Norte",
        "SE": "Sergipe",
    }


def test_builds_a_bounded_prompt_that_preserves_meaning_without_caricature() -> None:
    from myvoice import regional

    build_adaptation_messages = getattr(regional, "build_adaptation_messages", None)
    assert callable(build_adaptation_messages), "the prompt builder must exist"

    messages = build_adaptation_messages(
        state_code="PE",
        text="A reunião começa às 14 horas na sexta-feira.",
    )

    assert [message["role"] for message in messages] == ["system", "user"]
    assert "Pernambuco" in messages[1]["content"]
    assert "A reunião começa às 14 horas na sexta-feira." in messages[1]["content"]
    system_prompt = messages[0]["content"].lower()
    assert "preserve" in system_prompt
    assert "sem caricatura" in system_prompt
    assert "apenas o texto adaptado" in system_prompt
    assert "urls" in system_prompt
    assert "ordem das ideias" in system_prompt
    assert "grafia fonética" in system_prompt


def test_rejects_an_unknown_state_before_calling_the_provider() -> None:
    import pytest

    from myvoice import regional

    build_adaptation_messages = getattr(regional, "build_adaptation_messages", None)
    assert callable(build_adaptation_messages), "the prompt builder must exist"

    with pytest.raises(ValueError, match="Estado do Nordeste inválido"):
        build_adaptation_messages(state_code="SP", text="Olá")
