(() => {
  "use strict";

  const STATES = Object.freeze({
    AL: "Alagoas",
    BA: "Bahia",
    CE: "Ceará",
    MA: "Maranhão",
    PB: "Paraíba",
    PE: "Pernambuco",
    PI: "Piauí",
    RN: "Rio Grande do Norte",
    SE: "Sergipe",
  });

  const TERMINAL_STATUSES = new Set(["completed", "failed"]);
  const PENDING_STATUSES = new Set(["queued", "processing"]);
  const ACCEPTED_AUDIO_EXTENSIONS = new Set([
    "aac",
    "flac",
    "m4a",
    "mp3",
    "mp4",
    "ogg",
    "wav",
    "webm",
  ]);

  const $ = (selector, parent = document) => parent.querySelector(selector);

  const ui = {
    serverState: $("#server-state"),
    serverStateText: $("#server-state-text"),
    globalMessage: $("#global-message"),
    voiceForm: $("#voice-form"),
    voiceName: $("#voice-name"),
    voiceTranscript: $("#voice-transcript"),
    transcriptCount: $("#transcript-count"),
    voiceConsent: $("#voice-consent"),
    voiceSubmit: $("#voice-submit"),
    voiceList: $("#voice-list"),
    voiceCount: $("#voice-count"),
    voicesLoading: $("#voices-loading"),
    voicesEmpty: $("#voices-empty"),
    audioGuidance: $("#audio-guidance"),
    audioFile: $("#audio-file"),
    uploadBox: $("#upload-box"),
    recordBox: $("#record-box"),
    recordStart: $("#record-start"),
    recordStop: $("#record-stop"),
    recordLabel: $("#record-label"),
    recordTime: $("#record-time"),
    audioPreview: $("#audio-preview"),
    audioFileName: $("#audio-file-name"),
    audioFileMeta: $("#audio-file-meta"),
    referencePlayer: $("#reference-player"),
    audioRemove: $("#audio-remove"),
    adaptForm: $("#adapt-form"),
    stateSelect: $("#state-select"),
    originalText: $("#original-text"),
    originalCount: $("#original-count"),
    adaptedCard: $("#adapted-card"),
    adaptedPlaceholder: $("#adapted-placeholder"),
    adaptedText: $("#adapted-text"),
    adaptedCount: $("#adapted-count"),
    adaptedHelp: $("#adapted-help"),
    adaptedFooter: $("#adapted-footer"),
    adaptedModel: $("#adapted-model"),
    adaptStatus: $("#adapt-status"),
    adaptSubmit: $("#adapt-submit"),
    copyAdapted: $("#copy-adapted"),
    synthesisForm: $("#synthesis-form"),
    synthesisVoice: $("#synthesis-voice"),
    speedRange: $("#speed-range"),
    speedOutput: $("#speed-output"),
    stepsSelect: $("#steps-select"),
    synthesisSubmit: $("#synthesis-submit"),
    synthesisHint: $("#synthesis-hint"),
    currentJob: $("#current-job"),
    currentJobKicker: $("#current-job-kicker"),
    currentJobTitle: $("#current-job-title"),
    currentJobDescription: $("#current-job-description"),
    currentJobPlayer: $("#current-job-player"),
    currentJobError: $("#current-job-error"),
    currentJobLogs: $("#current-job-logs"),
    currentJobLogList: $("#current-job-log-list"),
    historyRefresh: $("#history-refresh"),
    historyLoading: $("#history-loading"),
    historyEmpty: $("#history-empty"),
    historyList: $("#history-list"),
  };

  const state = {
    voices: [],
    syntheses: [],
    selectedVoiceId: null,
    adaptation: null,
    adaptationStale: false,
    currentSynthesisId: null,
    selectedAudioFile: null,
    previewUrl: null,
    mediaRecorder: null,
    mediaStream: null,
    recordingChunks: [],
    recordingStartedAt: 0,
    recordingTimer: null,
    maxReferenceSeconds: 20,
    maxUploadBytes: 25 * 1024 * 1024,
    deepseekAvailable: true,
    historyPollTimer: null,
    pollFailures: 0,
    synthesisLogs: new Map(),
    logRequestsInFlight: new Set(),
  };

  let noticeTimer = null;

  function createElement(tag, options = {}, text = null) {
    const element = document.createElement(tag);
    for (const [key, value] of Object.entries(options)) {
      if (key === "className") {
        element.className = value;
      } else if (key === "dataset") {
        Object.assign(element.dataset, value);
      } else if (key === "attributes") {
        for (const [name, attributeValue] of Object.entries(value)) {
          element.setAttribute(name, String(attributeValue));
        }
      } else if (key in element) {
        element[key] = value;
      } else {
        element.setAttribute(key, String(value));
      }
    }
    if (text !== null) element.textContent = text;
    return element;
  }

  function icon(path) {
    const svg = createElement("svg", {
      attributes: { viewBox: "0 0 24 24", "aria-hidden": "true" },
    });
    svg.append(createElement("path", { attributes: { d: path } }));
    return svg;
  }

  function showNotice(message, type = "info", timeout = 6500) {
    window.clearTimeout(noticeTimer);
    ui.globalMessage.textContent = message;
    ui.globalMessage.dataset.type = type;
    ui.globalMessage.hidden = false;
    if (timeout > 0) {
      noticeTimer = window.setTimeout(() => {
        ui.globalMessage.hidden = true;
      }, timeout);
    }
  }

  function setBusy(button, busy) {
    button.setAttribute("aria-busy", String(busy));
    button.disabled = busy;
  }

  function errorMessage(error, fallback = "Não foi possível concluir esta ação.") {
    if (error instanceof Error && error.message) return error.message;
    return fallback;
  }

  function detailMessage(detail) {
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item) => item?.msg || item?.message || String(item))
        .filter(Boolean)
        .join(" · ");
    }
    if (detail && typeof detail === "object") {
      return detail.message || JSON.stringify(detail);
    }
    return "O serviço local devolveu uma resposta inesperada.";
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    const response = await fetch(path, { ...options, headers });
    const contentType = response.headers.get("content-type") || "";
    let payload = null;

    if (response.status !== 204) {
      if (contentType.includes("application/json")) {
        payload = await response.json();
      } else {
        payload = await response.text();
      }
    }

    if (!response.ok) {
      const message = payload?.detail ?? payload?.message ?? payload;
      throw new Error(detailMessage(message));
    }
    return payload;
  }

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1).replace(".", ",")} KB`;
    return `${(bytes / 1024 ** 2).toFixed(1).replace(".", ",")} MB`;
  }

  function formatDuration(seconds) {
    const value = Number(seconds);
    if (!Number.isFinite(value)) return "duração indisponível";
    if (value < 60) return `${value.toFixed(1).replace(".", ",")} s`;
    const minutes = Math.floor(value / 60);
    const rest = Math.round(value % 60);
    return `${minutes} min ${rest} s`;
  }

  function formatClock(milliseconds) {
    const seconds = Math.max(0, Math.floor(milliseconds / 1000));
    return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
  }

  function formatDate(value) {
    if (!value) return "data indisponível";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "data indisponível";
    return new Intl.DateTimeFormat("pt-BR", {
      dateStyle: "short",
      timeStyle: "short",
    }).format(date);
  }

  function formatSpeed(value) {
    return `${Number(value || 1).toFixed(1).replace(".", ",")}×`;
  }

  function setCounter(output, input) {
    output.value = String(input.value.length);
    output.textContent = String(input.value.length);
  }

  async function checkHealth() {
    try {
      const health = await api("/api/health");
      if (health?.status !== "ok") throw new Error("Serviço local indisponível");
      ui.serverState.dataset.status = "online";
      ui.serverStateText.textContent = "Serviço local pronto";
    } catch (_error) {
      ui.serverState.dataset.status = "offline";
      ui.serverStateText.textContent = "Serviço local indisponível";
    }
  }

  async function loadCapabilities() {
    try {
      const capabilities = await api("/api/capabilities");
      const reference = capabilities?.reference_audio || {};
      state.maxReferenceSeconds = Number(reference.max_seconds) || 20;
      state.maxUploadBytes = Number(reference.max_upload_bytes) || 25 * 1024 * 1024;
      state.deepseekAvailable = capabilities?.deepseek?.available !== false;

      const minSeconds = Number(reference.min_seconds) || 3;
      const maxSeconds = Number(reference.max_seconds) || 20;
      ui.audioGuidance.textContent = `Fale com naturalidade por ${minSeconds} a ${maxSeconds} segundos, sem música ou outras vozes ao fundo.`;

      if (!state.deepseekAvailable) {
        ui.adaptSubmit.disabled = true;
        ui.adaptStatus.dataset.type = "error";
        ui.adaptStatus.textContent = "A adaptação está indisponível. Configure a chave do DeepSeek no arquivo .env.";
      }
    } catch (_error) {
      // Os valores seguros definidos na interface continuam valendo.
    }
  }

  function chooseRecorderMimeType() {
    if (typeof MediaRecorder === "undefined") return "";
    const types = [
      "audio/webm;codecs=opus",
      "audio/ogg;codecs=opus",
      "audio/mp4",
      "audio/webm",
    ];
    return types.find((type) => MediaRecorder.isTypeSupported(type)) || "";
  }

  function extensionForMimeType(mimeType) {
    if (mimeType.includes("ogg")) return "ogg";
    if (mimeType.includes("mp4")) return "m4a";
    return "webm";
  }

  function stopMediaTracks() {
    if (state.mediaStream) {
      state.mediaStream.getTracks().forEach((track) => track.stop());
      state.mediaStream = null;
    }
  }

  function revokePreviewUrl() {
    if (state.previewUrl) {
      URL.revokeObjectURL(state.previewUrl);
      state.previewUrl = null;
    }
  }

  function clearSelectedAudio() {
    state.selectedAudioFile = null;
    ui.audioFile.value = "";
    revokePreviewUrl();
    ui.referencePlayer.pause();
    ui.referencePlayer.removeAttribute("src");
    ui.referencePlayer.load();
    ui.audioPreview.hidden = true;
    ui.audioFileName.textContent = "Amostra selecionada";
    ui.audioFileMeta.textContent = "";
  }

  function showAudioPreview(file, durationSeconds = null) {
    clearSelectedAudio();
    state.selectedAudioFile = file;
    state.previewUrl = URL.createObjectURL(file);
    ui.referencePlayer.src = state.previewUrl;
    ui.audioFileName.textContent = file.name || "Gravação do microfone";
    const details = [formatBytes(file.size)];
    if (Number.isFinite(durationSeconds)) details.push(`aprox. ${formatDuration(durationSeconds)}`);
    ui.audioFileMeta.textContent = details.filter(Boolean).join(" · ");
    ui.audioPreview.hidden = false;
  }

  function validateAudioFile(file) {
    if (!file) return "Escolha um arquivo de áudio.";
    const extension = (file.name.split(".").pop() || "").toLowerCase();
    if (!ACCEPTED_AUDIO_EXTENSIONS.has(extension)) {
      return "Esse formato não é aceito. Use WAV, MP3, M4A, AAC, FLAC, OGG, MP4 ou WebM.";
    }
    if (file.size > state.maxUploadBytes) {
      return `O arquivo ultrapassa o limite de ${formatBytes(state.maxUploadBytes)}.`;
    }
    if (file.size === 0) return "O arquivo de áudio está vazio.";
    return null;
  }

  function handleAudioFile(file) {
    if (!file) return;
    const validationError = validateAudioFile(file);
    if (validationError) {
      showNotice(validationError, "error");
      ui.audioFile.value = "";
      return;
    }
    showAudioPreview(file);
    showNotice("Amostra de voz selecionada. Confira a reprodução antes de salvar.", "success", 4200);
  }

  function updateRecordingTimer() {
    const elapsed = Date.now() - state.recordingStartedAt;
    ui.recordTime.textContent = formatClock(elapsed);
    if (elapsed >= state.maxReferenceSeconds * 1000) {
      stopRecording(true);
    }
  }

  function setRecordingUi(recording) {
    ui.recordBox.classList.toggle("is-recording", recording);
    ui.recordStart.disabled = recording;
    ui.recordStop.disabled = !recording;
    ui.audioFile.disabled = recording;
    ui.recordLabel.textContent = recording ? "Gravando sua voz…" : "Grave pelo microfone";
  }

  async function startRecording() {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      showNotice("Este navegador não permite gravação. Envie um arquivo de áudio no campo ao lado.", "error", 8500);
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.mediaStream = stream;
      const mimeType = chooseRecorderMimeType();
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);

      clearSelectedAudio();
      state.mediaRecorder = recorder;
      state.recordingChunks = [];
      state.recordingStartedAt = Date.now();

      recorder.addEventListener("dataavailable", (event) => {
        if (event.data.size > 0) state.recordingChunks.push(event.data);
      });

      recorder.addEventListener("error", () => {
        window.clearInterval(state.recordingTimer);
        state.recordingTimer = null;
        showNotice("A gravação foi interrompida pelo navegador. Tente novamente ou envie um arquivo.", "error");
        stopMediaTracks();
        setRecordingUi(false);
      });

      recorder.addEventListener("stop", () => {
        const duration = Math.min((Date.now() - state.recordingStartedAt) / 1000, state.maxReferenceSeconds);
        const type = recorder.mimeType || mimeType || "audio/webm";
        const blob = new Blob(state.recordingChunks, { type });
        const extension = extensionForMimeType(type);
        const file = new File([blob], `minha-voz-${Date.now()}.${extension}`, { type });
        state.recordingChunks = [];
        state.mediaRecorder = null;
        stopMediaTracks();
        setRecordingUi(false);
        ui.recordTime.textContent = formatClock(duration * 1000);

        if (blob.size === 0) {
          showNotice("A gravação ficou vazia. Confira o microfone e tente novamente.", "error");
          return;
        }
        showAudioPreview(file, duration);
        if (duration < 3) {
          showNotice("A gravação ficou curta. Faça uma amostra de pelo menos 3 segundos.", "error", 8500);
        } else {
          showNotice("Gravação pronta. Escute e escreva a transcrição exata abaixo.", "success");
        }
      }, { once: true });

      recorder.start(250);
      setRecordingUi(true);
      ui.recordTime.textContent = "00:00";
      state.recordingTimer = window.setInterval(updateRecordingTimer, 200);
    } catch (error) {
      stopMediaTracks();
      setRecordingUi(false);
      const permissionDenied = error?.name === "NotAllowedError" || error?.name === "SecurityError";
      showNotice(
        permissionDenied
          ? "O acesso ao microfone não foi permitido. Libere a permissão ou envie um arquivo de áudio."
          : "Não consegui acessar o microfone. Confira se ele está conectado ou envie um arquivo.",
        "error",
        9000,
      );
    }
  }

  function stopRecording(reachedLimit = false) {
    window.clearInterval(state.recordingTimer);
    state.recordingTimer = null;
    if (state.mediaRecorder?.state === "recording") {
      state.mediaRecorder.stop();
      ui.recordStop.disabled = true;
      if (reachedLimit) {
        showNotice(`A gravação parou ao chegar em ${state.maxReferenceSeconds} segundos.`, "info");
      }
    }
  }

  async function submitVoice(event) {
    event.preventDefault();
    if (!ui.voiceForm.reportValidity()) return;
    if (!state.selectedAudioFile) {
      showNotice("Grave sua voz ou envie um arquivo de áudio antes de salvar.", "error");
      ui.recordStart.focus();
      return;
    }

    const validationError = validateAudioFile(state.selectedAudioFile);
    if (validationError) {
      showNotice(validationError, "error");
      return;
    }

    const formData = new FormData();
    formData.append("name", ui.voiceName.value.trim());
    formData.append("transcript", ui.voiceTranscript.value.trim());
    formData.append("consent", String(ui.voiceConsent.checked));
    formData.append("audio", state.selectedAudioFile, state.selectedAudioFile.name);

    setBusy(ui.voiceSubmit, true);
    try {
      const voice = await api("/api/voices", { method: "POST", body: formData });
      state.voices = [voice, ...state.voices.filter((item) => item.id !== voice.id)];
      state.selectedVoiceId = voice.id;
      renderVoices();
      ui.voiceForm.reset();
      setCounter(ui.transcriptCount, ui.voiceTranscript);
      clearSelectedAudio();
      ui.recordTime.textContent = "00:00";
      showNotice(`A voz “${voice.name}” foi salva nesta máquina.`, "success", 7500);
    } catch (error) {
      showNotice(errorMessage(error, "Não foi possível salvar esta voz."), "error", 9000);
    } finally {
      setBusy(ui.voiceSubmit, false);
      updateSynthesisAvailability();
    }
  }

  async function loadVoices({ quiet = false } = {}) {
    if (!quiet) ui.voicesLoading.hidden = false;
    try {
      const voices = await api("/api/voices");
      state.voices = Array.isArray(voices) ? voices : [];
      renderVoices();
    } catch (error) {
      state.voices = [];
      renderVoices();
      if (!quiet) showNotice(errorMessage(error, "Não foi possível buscar as vozes."), "error", 9000);
    } finally {
      ui.voicesLoading.hidden = true;
    }
  }

  function renderVoices() {
    const availableIds = new Set(state.voices.map((voice) => voice.id));
    if (!availableIds.has(state.selectedVoiceId)) {
      state.selectedVoiceId = state.voices[0]?.id || null;
    }

    ui.voiceCount.textContent = String(state.voices.length);
    ui.voiceCount.setAttribute("aria-label", `${state.voices.length} ${state.voices.length === 1 ? "voz" : "vozes"}`);
    ui.voicesEmpty.hidden = state.voices.length !== 0;
    ui.voiceList.replaceChildren(...state.voices.map(renderVoiceCard));
    renderVoiceSelect();
    updateSynthesisAvailability();
  }

  function renderVoiceCard(voice) {
    const selected = voice.id === state.selectedVoiceId;
    const item = createElement("li", {
      className: "voice-card",
      dataset: { selected: String(selected), voiceId: voice.id },
    });
    const avatar = createElement("span", { className: "voice-avatar", attributes: { "aria-hidden": "true" } });
    avatar.append(icon("M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.9V21H8v2h8v-2h-3v-3.1A7 7 0 0 0 19 11h-2Z"));

    const main = createElement("div", { className: "voice-card-main" });
    const title = createElement("div", { className: "voice-card-title" });
    title.append(createElement("strong", {}, voice.name || "Voz sem nome"));
    if (selected) title.append(createElement("span", { className: "voice-selected-chip" }, "em uso"));
    const metadata = createElement("div", { className: "voice-meta" });
    metadata.append(
      createElement("span", {}, formatDuration(voice.duration_seconds)),
      createElement("span", {}, `Criada em ${formatDate(voice.created_at)}`),
    );
    main.append(title, metadata);

    const actions = createElement("div", { className: "voice-card-actions" });
    const selectButton = createElement("button", {
      className: "button button-secondary select-voice",
      type: "button",
      dataset: { action: "select", voiceId: voice.id },
      attributes: { "aria-label": `Usar a voz ${voice.name}` },
    }, "Usar");
    const deleteButton = createElement("button", {
      className: "icon-button",
      type: "button",
      dataset: { action: "delete", voiceId: voice.id },
      title: "Excluir voz",
      attributes: { "aria-label": `Excluir a voz ${voice.name}` },
    });
    deleteButton.append(icon("M8 7V5h8v2h4v2h-1.1l-.8 12H5.9L5.1 9H4V7h4Zm2 0h4V6h-4v1Zm-2.9 2 .7 10h8.4l.7-10H7.1ZM9 11h2v6H9v-6Zm4 0h2v6h-2v-6Z"));
    actions.append(selectButton, deleteButton);
    item.append(avatar, main, actions);
    return item;
  }

  function renderVoiceSelect() {
    const options = [];
    if (state.voices.length === 0) {
      options.push(createElement("option", { value: "" }, "Crie uma voz primeiro"));
    } else {
      options.push(createElement("option", { value: "" }, "Selecione uma voz"));
      for (const voice of state.voices) {
        options.push(createElement("option", { value: voice.id }, voice.name || "Voz sem nome"));
      }
    }
    ui.synthesisVoice.replaceChildren(...options);
    ui.synthesisVoice.disabled = state.voices.length === 0;
    if (state.selectedVoiceId) ui.synthesisVoice.value = state.selectedVoiceId;
  }

  async function handleVoiceListClick(event) {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const voiceId = button.dataset.voiceId;
    const voice = state.voices.find((item) => item.id === voiceId);
    if (!voice) return;

    if (button.dataset.action === "select") {
      state.selectedVoiceId = voiceId;
      renderVoices();
      showNotice(`A voz “${voice.name}” foi selecionada para a próxima leitura.`, "success", 4200);
      return;
    }

    if (button.dataset.action === "delete") {
      const confirmed = window.confirm(
        `Excluir a voz “${voice.name}”? As leituras ligadas a ela também serão removidas. Esta ação não pode ser desfeita.`,
      );
      if (!confirmed) return;
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      try {
        await api(`/api/voices/${encodeURIComponent(voiceId)}`, { method: "DELETE" });
        state.voices = state.voices.filter((item) => item.id !== voiceId);
        if (state.selectedVoiceId === voiceId) state.selectedVoiceId = null;
        renderVoices();
        await loadHistory({ quiet: true });
        showNotice(`A voz “${voice.name}” foi excluída.`, "success");
      } catch (error) {
        button.disabled = false;
        button.setAttribute("aria-busy", "false");
        showNotice(errorMessage(error, "Não foi possível excluir esta voz."), "error", 9000);
      }
    }
  }

  function markAdaptationStale(message = "O texto ou o estado mudou. Adapte novamente antes de gerar a voz.") {
    if (!state.adaptation) return;
    state.adaptationStale = true;
    ui.adaptedCard.dataset.state = "stale";
    ui.adaptedHelp.textContent = "Sugestão desatualizada";
    ui.adaptStatus.dataset.type = "error";
    ui.adaptStatus.textContent = message;
    updateSynthesisAvailability();
  }

  function onOriginalTextInput() {
    setCounter(ui.originalCount, ui.originalText);
    if (state.adaptation && ui.originalText.value.trim() !== state.adaptation.original_text) {
      markAdaptationStale();
    }
    updateSynthesisAvailability();
  }

  function onStateChange() {
    if (state.adaptation && ui.stateSelect.value !== state.adaptation.state_code) {
      markAdaptationStale("O estado mudou. Faça uma nova adaptação para manter o texto coerente.");
    }
    updateSynthesisAvailability();
  }

  async function submitAdaptation(event) {
    event.preventDefault();
    if (!ui.adaptForm.reportValidity()) return;
    if (!state.deepseekAvailable) {
      showNotice("A adaptação está indisponível até a chave do DeepSeek ser configurada no .env.", "error", 9000);
      return;
    }

    setBusy(ui.adaptSubmit, true);
    ui.adaptStatus.removeAttribute("data-type");
    ui.adaptStatus.textContent = `Adaptando ao jeito de falar de ${STATES[ui.stateSelect.value]}…`;
    try {
      const adaptation = await api("/api/adaptations", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          state_code: ui.stateSelect.value,
          text: ui.originalText.value.trim(),
        }),
      });
      state.adaptation = adaptation;
      state.adaptationStale = false;
      ui.adaptedText.value = adaptation.adapted_text || "";
      ui.adaptedText.hidden = false;
      ui.adaptedPlaceholder.hidden = true;
      ui.adaptedFooter.hidden = false;
      ui.adaptedCard.dataset.state = "ready";
      ui.adaptedHelp.textContent = `Sugestão para ${STATES[adaptation.state_code] || adaptation.state_code} · pode editar`;
      ui.adaptedModel.textContent = adaptation.model ? `Adaptado com ${adaptation.model}` : "Adaptado por IA";
      setCounter(ui.adaptedCount, ui.adaptedText);
      ui.adaptStatus.dataset.type = "success";
      ui.adaptStatus.textContent = "Sugestão pronta. Revise cada palavra antes de gerar o áudio.";
      updateSynthesisAvailability();
      ui.adaptedText.focus({ preventScroll: true });
      showNotice("Texto adaptado. Ele continua editável antes da leitura.", "success", 5200);
    } catch (error) {
      ui.adaptStatus.dataset.type = "error";
      ui.adaptStatus.textContent = errorMessage(error, "Não foi possível adaptar o texto.");
      showNotice(ui.adaptStatus.textContent, "error", 9000);
    } finally {
      setBusy(ui.adaptSubmit, false);
      if (!state.deepseekAvailable) ui.adaptSubmit.disabled = true;
    }
  }

  async function copyAdaptedText() {
    const text = ui.adaptedText.value;
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      showNotice("Texto adaptado copiado.", "success", 3200);
    } catch (_error) {
      ui.adaptedText.select();
      const copied = document.execCommand("copy");
      ui.adaptedText.setSelectionRange(0, 0);
      showNotice(copied ? "Texto adaptado copiado." : "Não foi possível copiar automaticamente.", copied ? "success" : "error");
    }
  }

  function updateSpeedUi() {
    const value = Number(ui.speedRange.value);
    const percent = ((value - 0.7) / 0.6) * 100;
    ui.speedRange.style.background = `linear-gradient(90deg, var(--earth) 0 ${percent}%, var(--line) ${percent}% 100%)`;
    ui.speedOutput.value = formatSpeed(value);
    ui.speedOutput.textContent = formatSpeed(value);
  }

  function updateSynthesisAvailability() {
    const hasVoice = Boolean(state.selectedVoiceId && state.voices.some((voice) => voice.id === state.selectedVoiceId));
    const hasAdaptation = Boolean(state.adaptation && !state.adaptationStale);
    const hasText = Boolean(ui.originalText.value.trim() && ui.adaptedText.value.trim());
    const busy = ui.synthesisSubmit.getAttribute("aria-busy") === "true";
    ui.synthesisSubmit.disabled = busy || !hasVoice || !hasAdaptation || !hasText;

    if (!hasVoice) {
      ui.synthesisHint.textContent = "Crie ou selecione uma voz para continuar.";
    } else if (!state.adaptation) {
      ui.synthesisHint.textContent = "Adapte um texto para liberar a geração.";
    } else if (state.adaptationStale) {
      ui.synthesisHint.textContent = "O texto mudou. Faça uma nova adaptação antes de gerar.";
    } else if (!hasText) {
      ui.synthesisHint.textContent = "O texto da leitura não pode ficar vazio.";
    } else {
      const voice = state.voices.find((item) => item.id === state.selectedVoiceId);
      ui.synthesisHint.textContent = `Pronto para gerar com “${voice?.name || "voz selecionada"}”. O processamento pode levar alguns instantes.`;
    }
  }

  async function submitSynthesis(event) {
    event.preventDefault();
    if (!ui.synthesisForm.reportValidity()) return;
    updateSynthesisAvailability();
    if (ui.synthesisSubmit.disabled) {
      showNotice(ui.synthesisHint.textContent, "error");
      return;
    }

    const payload = {
      voice_id: state.selectedVoiceId,
      adaptation_id: state.adaptation.id,
      state_code: state.adaptation.state_code,
      original_text: ui.originalText.value.trim(),
      spoken_text: ui.adaptedText.value.trim(),
      speed: Number(ui.speedRange.value),
      steps: Number(ui.stepsSelect.value),
    };

    setBusy(ui.synthesisSubmit, true);
    try {
      const synthesis = await api("/api/syntheses", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.syntheses = [synthesis, ...state.syntheses.filter((item) => item.id !== synthesis.id)];
      state.currentSynthesisId = synthesis.id;
      renderHistory();
      renderCurrentJob(synthesis);
      void loadSynthesisLogs(synthesis.id);
      scheduleHistoryPoll(700);
      showNotice("A leitura entrou na fila local. Esta página atualiza o resultado sozinha.", "success", 6500);
      ui.currentJob.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
    } catch (error) {
      showNotice(errorMessage(error, "Não foi possível iniciar a leitura."), "error", 9000);
    } finally {
      setBusy(ui.synthesisSubmit, false);
      updateSynthesisAvailability();
    }
  }

  function scheduleHistoryPoll(delay = 2400) {
    window.clearTimeout(state.historyPollTimer);
    const hasPending = state.syntheses.some((item) => PENDING_STATUSES.has(item.status));
    if (!hasPending) return;
    state.historyPollTimer = window.setTimeout(() => loadHistory({ quiet: true, fromPoll: true }), delay);
  }

  async function loadHistory({ quiet = false, fromPoll = false } = {}) {
    if (!quiet) ui.historyLoading.hidden = false;
    try {
      const syntheses = await api("/api/syntheses?limit=25");
      state.syntheses = Array.isArray(syntheses) ? syntheses : [];
      state.pollFailures = 0;
      if (!state.currentSynthesisId) {
        const activeSynthesis = state.syntheses.find((item) => PENDING_STATUSES.has(item.status));
        if (activeSynthesis) state.currentSynthesisId = activeSynthesis.id;
      }
      renderHistory();
      updateCurrentJobFromHistory();
      if (state.currentSynthesisId) void loadSynthesisLogs(state.currentSynthesisId);
    } catch (error) {
      state.pollFailures += 1;
      if (!quiet) showNotice(errorMessage(error, "Não foi possível carregar o histórico."), "error", 9000);
    } finally {
      ui.historyLoading.hidden = true;
      const retryDelay = fromPoll && state.pollFailures ? Math.min(12000, 2500 * (state.pollFailures + 1)) : 2400;
      scheduleHistoryPoll(retryDelay);
    }
  }

  function statusLabel(status) {
    return ({ queued: "Na fila", processing: "Processando", completed: "Pronto", failed: "Falhou" })[status] || status;
  }

  function renderHistory() {
    ui.historyEmpty.hidden = state.syntheses.length !== 0;
    ui.historyList.replaceChildren(...state.syntheses.map(renderHistoryCard));
  }

  function renderHistoryCard(synthesis) {
    const voice = state.voices.find((item) => item.id === synthesis.voice_id);
    const voiceName = voice?.name || "Voz local";
    const article = createElement("article", { className: "history-card", dataset: { synthesisId: synthesis.id } });
    const main = createElement("div", { className: "history-main" });
    const top = createElement("div", { className: "history-card-top" });
    top.append(createElement("h3", { title: voiceName }, voiceName));
    if (synthesis.state_code) {
      top.append(createElement("span", { className: "state-chip" }, STATES[synthesis.state_code] || synthesis.state_code));
    }
    top.append(createElement("span", { className: "status-badge", dataset: { status: synthesis.status } }, statusLabel(synthesis.status)));

    const metadata = createElement("p", { className: "history-meta" });
    metadata.append(
      createElement("span", {}, formatDate(synthesis.created_at)),
      createElement("span", {}, `${formatSpeed(synthesis.speed)} · ${synthesis.steps} passos`),
    );

    const details = createElement("details", { className: "history-text" });
    details.append(
      createElement("summary", {}, "Ver texto lido"),
      createElement("p", {}, synthesis.spoken_text || "Texto indisponível"),
    );
    main.append(top, metadata, details);

    const output = createElement("div", { className: "history-audio" });
    if (synthesis.status === "completed" && synthesis.audio_url) {
      output.append(createElement("audio", {
        controls: true,
        preload: "metadata",
        src: synthesis.audio_url,
        attributes: { "aria-label": `Leitura gerada com ${voiceName}` },
      }));
    } else if (synthesis.status === "failed") {
      const failure = createElement("div", { className: "history-failure" });
      failure.append(icon("M12 2 1 21h22L12 2Zm0 4 7.6 13H4.4L12 6Zm-1 4v5h2v-5h-2Zm0 6.5v2h2v-2h-2Z"));
      failure.append(createElement("span", {}, synthesis.error || "Não foi possível gerar este áudio."));
      output.append(failure);
    } else {
      const progress = createElement("div", { className: "history-progress" });
      progress.append(
        createElement("span", { className: "spinner", attributes: { "aria-hidden": "true" } }),
        createElement("span", {}, synthesis.status === "processing" ? "Criando o áudio…" : "Aguardando na fila…"),
      );
      output.append(progress);
    }
    article.append(main, output);
    return article;
  }

  function updateCurrentJobFromHistory() {
    if (!state.currentSynthesisId) return;
    const current = state.syntheses.find((item) => item.id === state.currentSynthesisId);
    if (current) {
      renderCurrentJob(current);
    } else {
      ui.currentJob.hidden = true;
      ui.currentJobLogs.hidden = true;
      ui.currentJobLogList.replaceChildren();
      state.currentSynthesisId = null;
    }
  }

  async function loadSynthesisLogs(synthesisId) {
    if (!synthesisId || state.logRequestsInFlight.has(synthesisId)) return;
    state.logRequestsInFlight.add(synthesisId);
    try {
      const events = await api(`/api/syntheses/${encodeURIComponent(synthesisId)}/logs?limit=100`);
      if (!Array.isArray(events)) return;
      state.synthesisLogs.set(synthesisId, events);
      if (state.currentSynthesisId === synthesisId) renderCurrentJobLogs(synthesisId);
    } catch (_error) {
      // A leitura continua acessível mesmo se o servidor ainda não expõe logs.
    } finally {
      state.logRequestsInFlight.delete(synthesisId);
    }
  }

  function renderCurrentJobLogs(synthesisId) {
    const events = state.synthesisLogs.get(synthesisId) || [];
    ui.currentJobLogs.hidden = events.length === 0;
    ui.currentJobLogList.replaceChildren(...events.map((event) => {
      const item = createElement("li", {
        className: "job-log",
        dataset: { level: event.level === "error" ? "error" : "info" },
      });
      const timestamp = createElement("time", {
        attributes: { datetime: event.created_at || "" },
      }, formatDate(event.created_at));
      item.append(
        timestamp,
        createElement("span", {}, event.message || "Atualização local indisponível."),
      );
      return item;
    }));
  }

  function renderCurrentJob(synthesis) {
    ui.currentJob.hidden = false;
    ui.currentJob.dataset.status = synthesis.status;
    ui.currentJobPlayer.hidden = true;
    ui.currentJobError.hidden = true;
    ui.currentJobPlayer.pause();
    renderCurrentJobLogs(synthesis.id);

    if (synthesis.status === "queued") {
      ui.currentJobKicker.textContent = "Preparando o áudio";
      ui.currentJobTitle.textContent = "Sua voz entrou na fila";
      ui.currentJobDescription.textContent = "O processamento acontece aqui na sua máquina. Esta página atualiza sozinha.";
    } else if (synthesis.status === "processing") {
      ui.currentJobKicker.textContent = "OmniVoice trabalhando";
      ui.currentJobTitle.textContent = "A voz está sendo criada";
      ui.currentJobDescription.textContent = "Na primeira leitura, o modelo pode baixar arquivos grandes e levar alguns minutos. Acompanhe os logs abaixo.";
    } else if (synthesis.status === "completed") {
      ui.currentJobKicker.textContent = "Leitura concluída";
      ui.currentJobTitle.textContent = "Sua voz ficou pronta";
      ui.currentJobDescription.textContent = "Dê o play para escutar. O arquivo continua guardado localmente.";
      if (synthesis.audio_url) {
        if (ui.currentJobPlayer.getAttribute("src") !== synthesis.audio_url) {
          ui.currentJobPlayer.src = synthesis.audio_url;
        }
        ui.currentJobPlayer.hidden = false;
      }
    } else {
      ui.currentJobKicker.textContent = "A geração parou";
      ui.currentJobTitle.textContent = "Não deu certo desta vez";
      ui.currentJobDescription.textContent = "Confira a configuração local e tente novamente.";
      ui.currentJobError.textContent = synthesis.error || "O modelo não conseguiu gerar o áudio.";
      ui.currentJobError.hidden = false;
    }
  }

  function wireEvents() {
    ui.voiceTranscript.addEventListener("input", () => setCounter(ui.transcriptCount, ui.voiceTranscript));
    ui.originalText.addEventListener("input", onOriginalTextInput);
    ui.adaptedText.addEventListener("input", () => {
      setCounter(ui.adaptedCount, ui.adaptedText);
      updateSynthesisAvailability();
    });
    ui.stateSelect.addEventListener("change", onStateChange);
    ui.speedRange.addEventListener("input", updateSpeedUi);
    ui.synthesisVoice.addEventListener("change", () => {
      state.selectedVoiceId = ui.synthesisVoice.value || null;
      renderVoices();
    });

    ui.recordStart.addEventListener("click", startRecording);
    ui.recordStop.addEventListener("click", () => stopRecording(false));
    ui.audioRemove.addEventListener("click", () => {
      clearSelectedAudio();
      ui.recordTime.textContent = "00:00";
      showNotice("A amostra foi removida.", "info", 3000);
    });
    ui.audioFile.addEventListener("change", () => handleAudioFile(ui.audioFile.files?.[0]));

    for (const eventName of ["dragenter", "dragover"]) {
      ui.uploadBox.addEventListener(eventName, (event) => {
        event.preventDefault();
        if (!ui.audioFile.disabled) ui.uploadBox.classList.add("is-dragging");
      });
    }
    for (const eventName of ["dragleave", "drop"]) {
      ui.uploadBox.addEventListener(eventName, (event) => {
        event.preventDefault();
        ui.uploadBox.classList.remove("is-dragging");
      });
    }
    ui.uploadBox.addEventListener("drop", (event) => {
      if (!ui.audioFile.disabled) handleAudioFile(event.dataTransfer?.files?.[0]);
    });

    ui.voiceForm.addEventListener("submit", submitVoice);
    ui.voiceList.addEventListener("click", handleVoiceListClick);
    ui.adaptForm.addEventListener("submit", submitAdaptation);
    ui.copyAdapted.addEventListener("click", copyAdaptedText);
    ui.synthesisForm.addEventListener("submit", submitSynthesis);
    ui.historyRefresh.addEventListener("click", async () => {
      setBusy(ui.historyRefresh, true);
      await loadHistory();
      setBusy(ui.historyRefresh, false);
    });

    window.addEventListener("beforeunload", () => {
      window.clearTimeout(state.historyPollTimer);
      window.clearInterval(state.recordingTimer);
      if (state.mediaRecorder?.state === "recording") state.mediaRecorder.stop();
      stopMediaTracks();
      revokePreviewUrl();
    });
  }

  async function init() {
    wireEvents();
    setCounter(ui.transcriptCount, ui.voiceTranscript);
    setCounter(ui.originalCount, ui.originalText);
    setCounter(ui.adaptedCount, ui.adaptedText);
    updateSpeedUi();
    updateSynthesisAvailability();

    await Promise.allSettled([
      checkHealth(),
      loadCapabilities(),
      loadVoices(),
      loadHistory(),
    ]);
  }

  init();
})();
