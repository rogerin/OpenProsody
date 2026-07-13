(() => {
  "use strict";

  const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled", "expired"]);
  const POLL_DELAYS = Object.freeze({
    queued: 3000,
    processing: 3000,
    encoding: 5000,
  });
  const STATUS_LABELS = Object.freeze({
    queued: "Na fila",
    processing: "Processando",
    encoding: "Codificando",
    completed: "Pronto",
    failed: "Falhou",
    cancelled: "Cancelado",
    expired: "Expirado",
  });

  function pollDelayFor(generations) {
    const delays = generations
      .filter((generation) => !TERMINAL_STATUSES.has(generation.status))
      .map((generation) => POLL_DELAYS[generation.status] || 3000);
    return delays.length ? Math.min(...delays) : null;
  }

  function progressLabel(generation) {
    const progress = generation?.progress;
    if (progress === null || progress === undefined) {
      return ({
        queued: "Aguardando na fila",
        processing: "Em processamento",
        encoding: "Codificando o vídeo",
      })[generation?.status] || STATUS_LABELS[generation?.status] || "Status indisponível";
    }
    return `${Math.max(0, Math.min(100, Number(progress)))}%`;
  }

  function safeErrorMessage(payload, fallback = "Não foi possível concluir esta ação.") {
    const detail = payload && typeof payload === "object" ? payload.detail : null;
    const error = payload && typeof payload === "object" ? payload.error : null;
    for (const candidate of [detail, error, payload]) {
      if (
        candidate
        && typeof candidate === "object"
        && typeof candidate.code === "string"
        && candidate.code.startsWith("AVATAR_")
        && typeof candidate.message === "string"
        && candidate.message.trim()
      ) {
        return candidate.message.trim();
      }
    }
    return fallback;
  }

  function nextCurrentGeneration(generations, currentId) {
    return generations.find((generation) => generation.id === currentId) || generations[0] || null;
  }

  function isAudioDurationAllowed(duration, maximum) {
    return duration === null || duration === undefined || duration <= maximum;
  }

  function safeVideoUrl(value, origin) {
    if (typeof value !== "string" || !value) return null;
    try {
      const url = new URL(value, origin);
      const expectedPath = /^\/api\/avatar-generations\/[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\/video$/i;
      if (url.origin !== origin || url.search || url.hash || !expectedPath.test(url.pathname)) return null;
      return url.pathname;
    } catch (_error) {
      return null;
    }
  }

  const exportsForTests = {
    pollDelayFor,
    progressLabel,
    safeErrorMessage,
    nextCurrentGeneration,
    isAudioDurationAllowed,
    safeVideoUrl,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = exportsForTests;
  if (typeof document === "undefined" || typeof window === "undefined") return;

  const feature = document.querySelector("[data-avatar-feature]");
  if (!feature) return;

  const elements = {
    form: document.querySelector("#avatar-form"),
    image: document.querySelector("#avatar-image"),
    imagePreview: document.querySelector("#avatar-image-preview"),
    imagePreviewContent: document.querySelector("#avatar-image-preview-content"),
    imageRemove: document.querySelector("#avatar-image-remove"),
    audio: document.querySelector("#avatar-audio"),
    audioPreview: document.querySelector("#avatar-audio-preview"),
    audioPlayer: document.querySelector("#avatar-audio-player"),
    audioDuration: document.querySelector("#avatar-audio-duration"),
    audioRemove: document.querySelector("#avatar-audio-remove"),
    prompt: document.querySelector("#avatar-prompt"),
    aspectRatio: document.querySelector("#avatar-aspect-ratio"),
    resolution: document.querySelector("#avatar-resolution"),
    seedField: document.querySelector("#avatar-seed-field"),
    seed: document.querySelector("#avatar-seed"),
    consent: document.querySelector("#avatar-consent"),
    submit: document.querySelector("#avatar-submit"),
    hint: document.querySelector("#avatar-form-hint"),
    current: document.querySelector("#avatar-current"),
    currentTitle: document.querySelector("#avatar-current-title"),
    currentStatus: document.querySelector("#avatar-current-status"),
    currentDescription: document.querySelector("#avatar-current-description"),
    progress: document.querySelector("#avatar-progress"),
    progressBar: document.querySelector("#avatar-progress-bar"),
    progressLabel: document.querySelector("#avatar-progress-label"),
    video: document.querySelector("#avatar-video-player"),
    error: document.querySelector("#avatar-error"),
    currentActions: document.querySelector("#avatar-current-actions"),
    history: document.querySelector("#avatar-history"),
    historyEmpty: document.querySelector("#avatar-history-empty"),
    historyLoading: document.querySelector("#avatar-history-loading"),
    historyRefresh: document.querySelector("#avatar-history-refresh"),
  };

  const state = {
    enabled: false,
    generations: [],
    currentId: null,
    imageUrl: null,
    audioUrl: null,
    pollTimer: null,
    pollFailures: 0,
    maxImageBytes: 10 * 1024 * 1024,
    maxAudioBytes: 25 * 1024 * 1024,
    maxDurationSeconds: 15,
    audioDurationSeconds: null,
    idempotencyKey: null,
  };

  function setHint(message, type = "info") {
    elements.hint.textContent = message;
    elements.hint.dataset.type = type;
  }

  function setBusy(button, busy) {
    button.disabled = busy;
    button.setAttribute("aria-busy", String(busy));
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    let response;
    try {
      response = await fetch(path, { ...options, headers });
    } catch (_error) {
      throw new Error("O serviço de avatar está indisponível.");
    }
    let payload = null;
    if (response.status !== 204 && (response.headers.get("content-type") || "").includes("application/json")) {
      try {
        payload = await response.json();
      } catch (_error) {
        payload = null;
      }
    }
    if (!response.ok) throw new Error(safeErrorMessage(payload));
    return payload;
  }

  function revokeUrl(key) {
    if (state[key]) {
      URL.revokeObjectURL(state[key]);
      state[key] = null;
    }
  }

  function clearImage() {
    revokeUrl("imageUrl");
    elements.image.value = "";
    elements.imagePreviewContent.removeAttribute("src");
    elements.imagePreview.hidden = true;
    state.idempotencyKey = null;
  }

  function clearAudio() {
    revokeUrl("audioUrl");
    elements.audio.value = "";
    elements.audioPlayer.pause();
    elements.audioPlayer.removeAttribute("src");
    elements.audioPlayer.load();
    elements.audioDuration.textContent = "Duração aguardando leitura";
    elements.audioPreview.hidden = true;
    state.audioDurationSeconds = null;
    state.idempotencyKey = null;
  }

  function validateFile(file, kind) {
    if (!file || file.size === 0) return `Escolha um arquivo de ${kind === "image" ? "imagem" : "áudio"} válido.`;
    const maxBytes = kind === "image" ? state.maxImageBytes : state.maxAudioBytes;
    if (file.size > maxBytes) {
      const megabytes = Math.round((maxBytes / (1024 * 1024)) * 10) / 10;
      return `O arquivo ultrapassa o limite de ${megabytes} MB.`;
    }
    return null;
  }

  function selectImage() {
    const file = elements.image.files?.[0];
    const validation = validateFile(file, "image");
    if (validation) {
      clearImage();
      setHint(validation, "error");
      return;
    }
    revokeUrl("imageUrl");
    state.imageUrl = URL.createObjectURL(file);
    elements.imagePreviewContent.src = state.imageUrl;
    elements.imagePreview.hidden = false;
    state.idempotencyKey = null;
    setHint("Imagem selecionada. Confira a prévia antes de gerar.");
  }

  function selectAudio() {
    const file = elements.audio.files?.[0];
    const validation = validateFile(file, "audio");
    if (validation) {
      clearAudio();
      setHint(validation, "error");
      return;
    }
    revokeUrl("audioUrl");
    state.audioUrl = URL.createObjectURL(file);
    elements.audioPlayer.src = state.audioUrl;
    elements.audioPreview.hidden = false;
    elements.audioDuration.textContent = "Lendo duração do áudio…";
    state.audioDurationSeconds = null;
    state.idempotencyKey = null;
    setHint("Áudio selecionado. Escute a prévia antes de gerar.");
  }

  function updateAudioDuration() {
    const duration = Number(elements.audioPlayer.duration);
    if (!Number.isFinite(duration)) {
      state.audioDurationSeconds = null;
      elements.audioDuration.textContent = "Duração indisponível";
      return;
    }
    state.audioDurationSeconds = duration;
    elements.audioDuration.textContent = `Duração do vídeo: ${duration.toFixed(1).replace(".", ",")} s`;
    if (duration > state.maxDurationSeconds) {
      setHint(`O áudio ultrapassa o limite de ${state.maxDurationSeconds} segundos.`, "error");
    }
  }

  function replaceSelectOptions(select, values) {
    if (!Array.isArray(values) || values.length === 0) return;
    const selected = select.value;
    select.replaceChildren(...values.map((value) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      return option;
    }));
    if (values.includes(selected)) select.value = selected;
  }

  async function loadCapabilities() {
    let capabilities;
    try {
      capabilities = await api("/api/capabilities");
    } catch (_error) {
      feature.hidden = true;
      return;
    }
    const avatar = capabilities?.avatar_video;
    if (avatar?.enabled !== true) {
      feature.hidden = true;
      return;
    }
    state.enabled = true;
    state.maxImageBytes = Number(avatar.limits?.max_image_bytes) || state.maxImageBytes;
    state.maxAudioBytes = Number(avatar.limits?.max_audio_bytes) || state.maxAudioBytes;
    state.maxDurationSeconds = Number(avatar.limits?.max_duration_seconds) || state.maxDurationSeconds;
    replaceSelectOptions(elements.resolution, avatar.options?.resolutions);
    replaceSelectOptions(elements.aspectRatio, avatar.options?.aspect_ratios);
    const seedSupported = !(avatar.options?.seed_supported === false);
    elements.seedField.hidden = !seedSupported;
    elements.seed.disabled = !seedSupported;
    if (!seedSupported) elements.seed.value = "";
    feature.hidden = false;
    await loadHistory({ quiet: true });
  }

  function statusDescription(generation) {
    return ({
      queued: "A solicitação aguarda o worker de vídeo.",
      processing: "O provider está gerando os frames do avatar.",
      encoding: "Os frames e o áudio estão sendo codificados.",
      completed: "O vídeo está pronto para reprodução.",
      failed: "A geração terminou com uma falha segura.",
      cancelled: "A geração foi cancelada.",
      expired: "O prazo de retenção terminou e o vídeo foi removido.",
    })[generation.status] || "Status recebido do serviço de avatar.";
  }

  function actionButton(action, id, label, className = "button button-secondary button-small") {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.dataset.avatarAction = action;
    button.dataset.generationId = id;
    button.textContent = label;
    return button;
  }

  function downloadLink(generation) {
    const href = safeVideoUrl(generation.video_url, window.location.origin);
    if (!href) return null;
    const download = document.createElement("a");
    download.className = "button button-secondary button-small";
    download.href = href;
    download.download = `avatar-${generation.id}.mp4`;
    download.textContent = "Baixar vídeo";
    return download;
  }

  function generationActions(generation) {
    const actions = [];
    if (!TERMINAL_STATUSES.has(generation.status)) {
      actions.push(actionButton("cancel", generation.id, "Cancelar", "button button-danger-soft button-small"));
    }
    if (["failed", "cancelled"].includes(generation.status)) {
      actions.push(actionButton("retry", generation.id, "Tentar novamente"));
    }
    if (TERMINAL_STATUSES.has(generation.status)) {
      actions.push(actionButton("delete", generation.id, "Excluir", "text-button"));
    }
    return actions;
  }

  function renderCurrent(generation) {
    if (!generation) return;
    state.currentId = generation.id;
    elements.current.dataset.status = generation.status;
    elements.currentTitle.textContent = `Avatar ${STATUS_LABELS[generation.status] || generation.status}`;
    elements.currentStatus.textContent = STATUS_LABELS[generation.status] || generation.status;
    elements.currentStatus.dataset.status = generation.status;
    elements.currentDescription.textContent = statusDescription(generation);
    elements.error.hidden = true;
    elements.video.hidden = true;
    elements.video.pause();
    elements.currentActions.replaceChildren(...generationActions(generation));

    const active = !TERMINAL_STATUSES.has(generation.status);
    elements.progress.hidden = !active;
    if (active) {
      elements.progressLabel.textContent = progressLabel(generation);
      if (generation.progress === null || generation.progress === undefined) {
        elements.progressBar.removeAttribute("value");
      } else {
        elements.progressBar.value = Number(generation.progress);
      }
    }

    const videoUrl = safeVideoUrl(generation.video_url, window.location.origin);
    if (generation.status === "completed" && videoUrl) {
      elements.video.src = videoUrl;
      elements.video.hidden = false;
      const download = downloadLink(generation);
      if (download) elements.currentActions.prepend(download);
    } else {
      elements.video.removeAttribute("src");
      elements.video.load();
    }
    if (generation.error?.code && generation.error?.message) {
      elements.error.textContent = safeErrorMessage({ error: generation.error });
      elements.error.hidden = false;
    }
  }

  function resetCurrent() {
    state.currentId = null;
    elements.current.dataset.status = "idle";
    elements.currentTitle.textContent = "Nenhum vídeo em andamento";
    elements.currentStatus.textContent = "Aguardando";
    delete elements.currentStatus.dataset.status;
    elements.currentDescription.textContent = "Preencha os campos ao lado para começar.";
    elements.progress.hidden = true;
    elements.progressBar.removeAttribute("value");
    elements.progressLabel.textContent = "Em processamento";
    elements.video.pause();
    elements.video.removeAttribute("src");
    elements.video.load();
    elements.video.hidden = true;
    elements.error.textContent = "";
    elements.error.hidden = true;
    elements.currentActions.replaceChildren();
  }

  function renderHistoryCard(generation) {
    const article = document.createElement("article");
    article.className = "avatar-history-card";
    article.dataset.generationId = generation.id;
    const main = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = generation.prompt || "Avatar sem orientação textual";
    const metadata = document.createElement("p");
    metadata.className = "history-meta";
    const created = generation.created_at ? new Date(generation.created_at).toLocaleString("pt-BR") : "Data indisponível";
    metadata.textContent = `${created} · ${generation.resolution} · ${generation.aspect_ratio}`;
    const status = document.createElement("span");
    status.className = "status-badge";
    status.dataset.status = generation.status;
    status.textContent = progressLabel(generation);
    main.append(title, metadata, status);
    const actions = document.createElement("div");
    actions.className = "avatar-history-actions";
    if (generation.status === "completed" && generation.video_url) {
      const show = actionButton("select", generation.id, "Ver vídeo");
      const download = downloadLink(generation);
      actions.append(show);
      if (download) actions.append(download);
    }
    actions.append(...generationActions(generation));
    article.append(main, actions);
    return article;
  }

  function renderHistory() {
    elements.historyEmpty.hidden = state.generations.length > 0;
    elements.history.replaceChildren(...state.generations.map(renderHistoryCard));
    const current = nextCurrentGeneration(state.generations, state.currentId);
    if (current) renderCurrent(current);
    else resetCurrent();
  }

  function stopPolling() {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  function schedulePolling() {
    stopPolling();
    if (document.hidden) return;
    const delay = pollDelayFor(state.generations);
    if (delay === null) return;
    const backoff = state.pollFailures ? Math.min(15000, delay * (state.pollFailures + 1)) : delay;
    state.pollTimer = window.setTimeout(() => loadHistory({ quiet: true, fromPoll: true }), backoff);
  }

  async function loadHistory({ quiet = false, fromPoll = false } = {}) {
    if (!state.enabled) return;
    if (!quiet) elements.historyLoading.hidden = false;
    try {
      const generations = await api("/api/avatar-generations?limit=25");
      state.generations = Array.isArray(generations) ? generations : [];
      state.pollFailures = 0;
      if (!state.currentId) {
        state.currentId = state.generations.find((generation) => !TERMINAL_STATUSES.has(generation.status))?.id
          || state.generations[0]?.id
          || null;
      }
      renderHistory();
    } catch (error) {
      state.pollFailures += 1;
      if (!quiet) setHint(error.message, "error");
    } finally {
      elements.historyLoading.hidden = true;
      if (fromPoll || state.generations.length) schedulePolling();
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (!elements.form.reportValidity()) return;
    const image = elements.image.files?.[0];
    const audio = elements.audio.files?.[0];
    const validation = validateFile(image, "image") || validateFile(audio, "audio");
    if (validation) {
      setHint(validation, "error");
      return;
    }
    if (!elements.consent.checked) {
      setHint("Confirme que você tem autorização para usar a imagem e o áudio.", "error");
      return;
    }
    if (!isAudioDurationAllowed(state.audioDurationSeconds, state.maxDurationSeconds)) {
      setHint(`O áudio ultrapassa o limite de ${state.maxDurationSeconds} segundos.`, "error");
      return;
    }
    const formData = new FormData();
    formData.append("image", image, image.name);
    formData.append("audio", audio, audio.name);
    formData.append("consent", String(elements.consent.checked));
    formData.append("prompt", elements.prompt.value.trim());
    formData.append("aspect_ratio", elements.aspectRatio.value);
    formData.append("resolution", elements.resolution.value);
    if (elements.seed.value !== "") formData.append("seed", elements.seed.value);

    setBusy(elements.submit, true);
    setHint("Enviando os arquivos validados…");
    try {
      const headers = {};
      state.idempotencyKey ||= window.crypto?.randomUUID
        ? window.crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
      headers["Idempotency-Key"] = state.idempotencyKey;
      const generation = await api("/api/avatar-generations", { method: "POST", headers, body: formData });
      state.idempotencyKey = null;
      state.generations = [generation, ...state.generations.filter((item) => item.id !== generation.id)];
      state.currentId = generation.id;
      renderHistory();
      renderCurrent(generation);
      schedulePolling();
      setHint("A geração entrou na fila. O status será atualizado automaticamente.", "success");
      elements.current.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
    } catch (error) {
      setHint(error.message, "error");
    } finally {
      setBusy(elements.submit, false);
    }
  }

  async function runAction(action, id, button) {
    setBusy(button, true);
    try {
      if (action === "select") {
        const selected = state.generations.find((generation) => generation.id === id);
        if (selected) renderCurrent(selected);
        return;
      }
      if (action === "cancel") {
        const updated = await api(`/api/avatar-generations/${encodeURIComponent(id)}/cancel`, { method: "POST" });
        mergeGeneration(updated);
      } else if (action === "retry") {
        const created = await api(`/api/avatar-generations/${encodeURIComponent(id)}/retry`, { method: "POST" });
        state.currentId = created.id;
        mergeGeneration(created);
      } else if (action === "delete") {
        await api(`/api/avatar-generations/${encodeURIComponent(id)}`, { method: "DELETE" });
        state.generations = state.generations.filter((generation) => generation.id !== id);
        if (state.currentId === id) state.currentId = state.generations[0]?.id || null;
        renderHistory();
      }
      schedulePolling();
    } catch (error) {
      setHint(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  function mergeGeneration(generation) {
    state.generations = [generation, ...state.generations.filter((item) => item.id !== generation.id)];
    renderHistory();
    if (state.currentId === generation.id) renderCurrent(generation);
  }

  function actionHandler(event) {
    const button = event.target.closest("[data-avatar-action]");
    if (!button) return;
    void runAction(button.dataset.avatarAction, button.dataset.generationId, button);
  }

  function cleanup() {
    stopPolling();
    revokeUrl("imageUrl");
    revokeUrl("audioUrl");
  }

  elements.form.addEventListener("submit", submit);
  elements.image.addEventListener("change", selectImage);
  elements.audio.addEventListener("change", selectAudio);
  elements.audioPlayer.addEventListener("loadedmetadata", updateAudioDuration);
  for (const input of [elements.prompt, elements.aspectRatio, elements.resolution, elements.seed, elements.consent]) {
    input.addEventListener("change", () => {
      state.idempotencyKey = null;
    });
  }
  elements.imageRemove.addEventListener("click", clearImage);
  elements.audioRemove.addEventListener("click", clearAudio);
  elements.currentActions.addEventListener("click", actionHandler);
  elements.history.addEventListener("click", actionHandler);
  elements.historyRefresh.addEventListener("click", async () => {
    setBusy(elements.historyRefresh, true);
    await loadHistory();
    setBusy(elements.historyRefresh, false);
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopPolling();
    } else if (state.enabled) {
      void loadHistory({ quiet: true });
    }
  });
  window.addEventListener("beforeunload", cleanup);

  void loadCapabilities();
})();
