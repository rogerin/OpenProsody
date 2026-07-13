import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
from test_avatar_api import _NoopQueue, _settings

STATIC_ROOT = Path(__file__).parents[1] / "src" / "myvoice" / "static"


def test_avatar_studio_is_progressively_disclosed_and_has_accessible_controls(tmp_path) -> None:
    from myvoice.api import create_app

    app = create_app(
        settings=_settings(tmp_path, avatar_video_enabled=False),
        synthesis_queue=_NoopQueue(),
    )
    with TestClient(app) as client:
        page = client.get("/")
        script = client.get("/static/avatar.js")

    assert page.status_code == 200
    assert '<section class="studio-section avatar-studio" id="avatar-video"' in page.text
    assert "data-avatar-feature hidden" in page.text
    assert 'id="avatar-form"' in page.text
    assert 'id="avatar-image"' in page.text
    assert 'id="avatar-audio"' in page.text
    assert 'id="avatar-consent"' in page.text
    assert 'id="avatar-seed-field"' in page.text
    assert 'max="4294967295"' in page.text
    assert "arquivos privados" in page.text
    assert "processamento local" not in page.text
    assert 'id="avatar-current" role="region" aria-labelledby="avatar-current-title"' in page.text
    assert 'id="avatar-current-announcement" role="status" aria-live="polite"' in page.text
    assert 'aria-atomic="true"' in page.text
    assert 'id="avatar-video-player"' in page.text
    assert 'id="avatar-history" aria-live="polite"' in page.text
    assert '<script src="/static/avatar.js" defer></script>' in page.text
    assert script.status_code == 200
    assert "img-src 'self' data: blob:" in page.headers["content-security-policy"]


def test_avatar_script_implements_real_status_polling_and_safe_rendering() -> None:
    source = (STATIC_ROOT / "avatar.js").read_text(encoding="utf-8")

    assert (
        'const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled", "expired"])'
        in source
    )
    assert "queued: 3000" in source
    assert "processing: 3000" in source
    assert "encoding: 5000" in source
    assert 'document.addEventListener("visibilitychange"' in source
    assert "if (document.hidden)" in source
    assert "progress === null || progress === undefined" in source
    assert "URL.revokeObjectURL" in source
    assert "window.clearTimeout" in source
    assert 'formData.append("consent", String(elements.consent.checked))' in source
    assert "api(`/api/avatar-generations/${encodeURIComponent(id)}/cancel`" in source
    assert "api(`/api/avatar-generations/${encodeURIComponent(id)}/retry`" in source
    assert "api(`/api/avatar-generations/${encodeURIComponent(id)}`" in source

    checked = subprocess.run(
        ["node", "--check", str(STATIC_ROOT / "avatar.js")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stderr


def test_avatar_script_exposes_tested_status_helpers_without_faking_progress() -> None:
    script = STATIC_ROOT / "avatar.js"
    program = f"""
      const assert = require('node:assert/strict');
      const avatar = require({str(script)!r});
      assert.equal(avatar.pollDelayFor([{{status: 'queued'}}]), 3000);
      assert.equal(avatar.pollDelayFor([{{status: 'processing'}}]), 3000);
      assert.equal(avatar.pollDelayFor([{{status: 'encoding'}}]), 5000);
      assert.equal(avatar.pollDelayFor([{{status: 'completed'}}]), null);
      assert.equal(
        avatar.progressLabel({{status: 'processing', progress: null}}),
        'Em processamento',
      );
      assert.equal(avatar.progressLabel({{status: 'processing', progress: 42}}), '42%');
      assert.equal(
        avatar.safeErrorMessage({{
          detail: {{code: 'AVATAR_AUDIO_INVALID', message: 'Áudio inválido.'}},
        }}),
        'Áudio inválido.',
      );
      assert.equal(avatar.safeErrorMessage('token=secret'), 'Não foi possível concluir esta ação.');
      const jobs = [{{id: 'new'}}, {{id: 'old'}}];
      assert.equal(avatar.nextCurrentGeneration(jobs, 'old').id, 'old');
      assert.equal(avatar.nextCurrentGeneration(jobs, 'removed').id, 'new');
      assert.equal(avatar.nextCurrentGeneration([], 'removed'), null);
      assert.equal(avatar.isAudioDurationAllowed(null, 15), true);
      assert.equal(avatar.isAudioDurationAllowed(15, 15), true);
      assert.equal(avatar.isAudioDurationAllowed(15.1, 15), false);
      assert.equal(
        avatar.safeVideoUrl(
          '/api/avatar-generations/11111111-1111-4111-8111-111111111111/video',
          'http://localhost:8000',
        ),
        '/api/avatar-generations/11111111-1111-4111-8111-111111111111/video',
      );
      assert.equal(avatar.safeVideoUrl('javascript:alert(1)', 'http://localhost:8000'), null);
      assert.equal(
        avatar.safeVideoUrl('https://evil.example/video', 'http://localhost:8000'),
        null,
      );
    """
    result = subprocess.run(
        ["node", "-e", program],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_avatar_frontend_respects_provider_capabilities_and_submission_guards() -> None:
    source = (STATIC_ROOT / "avatar.js").read_text(encoding="utf-8")

    assert "avatar.options?.seed_supported === false" in source
    assert "elements.seedField.hidden = !seedSupported" in source
    assert "elements.seed.disabled = !seedSupported" in source
    assert "!isAudioDurationAllowed(state.audioDurationSeconds, state.maxDurationSeconds)" in source
    assert "function resetCurrent()" in source
    assert 'elements.video.removeAttribute("src")' in source
    assert "elements.currentActions.replaceChildren()" in source
    assert "state.idempotencyKey ||=" in source
    assert "state.idempotencyKey = null" in source
    assert "download = `avatar-${generation.id}.mp4`" in source
