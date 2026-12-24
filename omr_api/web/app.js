const state = {
  exams: [],
  classes: [],
  currentScan: null,
  lastImageUrl: null,
  lastOverlayUrl: null,
  stream: null,
  pairing: null,
  pairSeen: new Set(),
  phoneToken: new URLSearchParams(location.search).get("pair_token"),
  preflightTimer: null,
  lastMotion: null,
  stableFrames: 0,
  cameraBusy: false,
  captureLocked: false,
  sheetJobId: null,
  scanJobId: null,
  jobPolls: {},
  studentDrafts: [],
  currentAnswerKey: [],
  annulledPolicy: "credit",
  editingExamId: null,
  editingClassId: null,
};

const $ = (selector) => document.querySelector(selector);
const apiKeyInput = $("#api-key");
const notice = $("#notice");
apiKeyInput.value = localStorage.getItem("omr-api-key") || "";
if (apiKeyInput.value) $("#api-key-status").textContent = "Chave salva. Clique em Conectar para validar.";

function showNotice(message, isError = false) {
  notice.textContent = message;
  notice.classList.toggle("error", isError);
  notice.hidden = false;
}

function clearNotice() {
  notice.hidden = true;
  notice.textContent = "";
}

async function api(path, options = {}) {
  const key = (apiKeyInput.value || localStorage.getItem("omr-api-key") || "").trim();
  if (!key && path !== "/v1/health") throw new Error("O campo Chave do serviço está vazio. Digite a chave e pressione Tab para validar.");
  const headers = new Headers(options.headers || {});
  if (key) headers.set("X-API-Key", key);
  const response = await fetch(path, { ...options, headers });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    if (response.status === 401) throw new Error("A chave foi rejeitada pelo serviço. Confira a chave configurada ao iniciar o servidor.");
    throw new Error(body.error?.message || `Falha HTTP ${response.status}.`);
  }
  return response;
}

function fillSelect(select, items, placeholder, selectedId = "") {
  select.replaceChildren();
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = placeholder;
  select.append(empty);
  for (const item of items) {
    const option = document.createElement("option");
    option.value = item.id;
    option.textContent = item.title ? `${item.title} (${item.questions} questões)` : `${item.name} (${item.student_count})`;
    select.append(option);
  }
  if (selectedId && items.some((item) => item.id === selectedId)) select.value = selectedId;
}

async function reloadLists() {
  try {
    const [examsResponse, classesResponse] = await Promise.all([
      api("/v1/exams"), api("/v1/classes"),
    ]);
    state.exams = await examsResponse.json();
    state.classes = await classesResponse.json();
    fillSelect($("#template-exam"), state.exams, "Selecione uma avaliação");
    fillSelect($("#batch-exam"), state.exams, "Selecione uma avaliação");
    fillSelect($("#batch-class"), state.classes, "Usar uma planilha CSV/XLSX");
    fillSelect($("#scan-exam"), state.exams, "Selecione uma avaliação");
    fillSelect($("#scan-class"), state.classes, "Selecione uma turma");
    fillSelect($("#scan-batch-exam"), state.exams, "Selecione uma avaliação");
    fillSelect($("#scan-batch-class"), state.classes, "Selecione uma turma");
    fillSelect($("#results-exam"), state.exams, "Selecione uma avaliação");
    renderExamList();
    renderClassList();
  } catch (error) {
    showNotice(error.message, true);
  }
}

document.querySelectorAll(".tab").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".tab, .panel").forEach((element) => element.classList.remove("active"));
    button.classList.add("active");
    $(`#panel-${button.dataset.panel}`).classList.add("active");
    const pageCopy = {
      setup: ["Cadastros", "Prepare avaliações e listas de alunos para a leitura."],
      template: ["Modelos e lotes", "Gere folhas padronizadas para impressão individual ou por turma."],
      scan: ["Correção", "Capture folhas, revise as respostas e acompanhe digitalizações em lote."],
      results: ["Resultados", "Exporte os dados revisados da avaliação selecionada."],
    }[button.dataset.panel];
    $("#page-title").textContent = pageCopy[0];
    $("#page-subtitle").textContent = pageCopy[1];
    if (apiKeyInput.value.trim()) reloadLists();
  });
});

function renderExamList() {
  const list = $("#exam-list");
  list.replaceChildren();
  if (!state.exams.length) {
    list.innerHTML = '<p class="empty-draft">Nenhuma avaliação cadastrada ainda.</p>';
    return;
  }
  for (const exam of state.exams) {
    const row = document.createElement("div");
    row.className = "record-row";
    const copy = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = exam.title;
    const detail = document.createElement("small");
    detail.textContent = `${exam.questions} questões · ${exam.choices} alternativas`;
    copy.append(title, detail);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "text-button danger-text";
    remove.textContent = "Excluir";
    remove.addEventListener("click", async () => {
      if (!confirm(`Excluir “${exam.title}” e as leituras associadas?`)) return;
      try {
        await api(`/v1/exams/${exam.id}`, { method: "DELETE" });
        showNotice(`Avaliação “${exam.title}” excluída.`);
        await reloadLists();
      } catch (error) { showNotice(error.message, true); }
    });
    const actions = document.createElement("div");
    actions.className = "button-row";
    const edit = document.createElement("button");
    edit.type = "button"; edit.className = "text-button"; edit.textContent = "Editar";
    edit.addEventListener("click", async () => {
      try {
        const response = await api(`/v1/exams/${exam.id}`);
        const data = await response.json();
        state.editingExamId = data.id;
        $("#exam-form [name=title]").value = data.title;
        $("#exam-form [name=questions]").value = data.questions;
        $("#exam-form [name=choices]").value = data.choices;
        $("#exam-form [name=annulled_policy]").value = data.annulled_policy || "credit";
        state.answerDraft = data.answer_key.slice();
        state.annulledDraft = new Set(data.answer_key.map((value, index) => value === null ? index : -1).filter((index) => index >= 0));
        renderAnswerEditor();
        $("#exam-submit").textContent = "Salvar alterações";
        $("#exam-form").scrollIntoView({ behavior: "smooth", block: "center" });
      } catch (error) { showNotice(error.message, true); }
    });
    actions.append(edit, remove);
    row.append(copy, actions);
    list.append(row);
  }
}

function renderClassList() {
  const list = $("#class-list");
  if (!list) return;
  list.replaceChildren();
  if (!state.classes.length) { list.innerHTML = '<p class="empty-draft">Nenhuma turma cadastrada ainda.</p>'; return; }
  for (const item of state.classes) {
    const row = document.createElement("div"); row.className = "record-row";
    const copy = document.createElement("div"); const title = document.createElement("strong"); title.textContent = item.name;
    const detail = document.createElement("small"); detail.textContent = `${item.student_count} aluno(s)`; copy.append(title, detail);
    const actions = document.createElement("div"); actions.className = "button-row";
    const edit = document.createElement("button"); edit.type = "button"; edit.className = "text-button"; edit.textContent = "Editar";
    edit.addEventListener("click", async () => {
      try {
        const response = await api(`/v1/classes/${item.id}`); const data = await response.json();
        state.editingClassId = data.id; state.studentDrafts = data.students.map(({name, series, call_number, registration}) => ({name, series, call_number, registration}));
        $("#class-form [name=name]").value = data.name; renderStudentDrafts();
        $("#class-submit").textContent = "Salvar alterações";
        $("#class-form").scrollIntoView({behavior:"smooth", block:"center"});
      } catch (error) { showNotice(error.message, true); }
    });
    const remove = document.createElement("button"); remove.type = "button"; remove.className = "text-button danger-text"; remove.textContent = "Excluir";
    remove.addEventListener("click", async () => {
      if (!confirm(`Excluir a turma “${item.name}” e seus alunos?`)) return;
      try { await api(`/v1/classes/${item.id}`, {method:"DELETE"}); await reloadLists(); showNotice(`Turma “${item.name}” excluída.`); }
      catch (error) { showNotice(error.message, true); }
    });
    actions.append(edit, remove); row.append(copy, actions); list.append(row);
  }
}

function renderAnswerEditor() {
  const count = Number($("#exam-form [name=questions]").value) || 1;
  const choices = Number($("#exam-form [name=choices]").value);
  const previous = state.answerDraft || [];
  state.answerDraft = Array.from({ length: count }, (_, index) => previous[index] ?? null);
  const editor = $("#answer-editor");
  editor.replaceChildren();
  const letters = "ABCDE".slice(0, choices);
  state.answerDraft.forEach((selected, index) => {
    const row = document.createElement("div");
    row.className = `answer-entry${selected !== null ? " answered" : ""}`;
    const label = document.createElement("strong");
    label.textContent = `Questão ${index + 1}`;
    row.append(label);
    const controls = document.createElement("div");
    controls.className = "answer-options";
    for (const letter of [...letters, "X"]) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `answer-option${selected === (letter === "X" ? null : letter) && letter !== "X" ? " selected" : ""}${letter === "X" && selected === null ? " annul-option" : ""}`;
      button.textContent = letter === "X" ? "Anular" : letter;
      button.setAttribute("aria-pressed", String(letter === "X" ? false : selected === letter));
      button.addEventListener("click", () => {
        state.answerDraft[index] = letter === "X" ? null : letter;
        state.annulledDraft ||= new Set();
        if (letter === "X") state.annulledDraft.add(index); else state.annulledDraft.delete(index);
        renderAnswerEditor();
      });
      controls.append(button);
    }
    if (state.annulledDraft?.has(index)) row.classList.add("annulled");
    row.append(controls);
    editor.append(row);
  });
  const answered = state.answerDraft.reduce((total, choice, index) => total + (choice !== null || state.annulledDraft?.has(index) ? 1 : 0), 0);
  $("#answer-progress").textContent = `${answered} de ${count} respondidas`;
}

$("#exam-form [name=questions]").addEventListener("input", renderAnswerEditor);
$("#exam-form [name=choices]").addEventListener("change", renderAnswerEditor);
renderAnswerEditor();

$("#confirm-api-key").addEventListener("click", async () => {
  const key = apiKeyInput.value.trim();
  const status = $("#api-key-status");
  status.classList.remove("connected");
  if (!key) { status.textContent = "Cole a chave do servidor antes de conectar."; return; }
  status.textContent = "Validando chave…";
  try {
    const response = await fetch("/v1/exams", { headers: { "X-API-Key": key } });
    if (!response.ok) throw new Error(response.status === 401 ? "A chave não foi aceita pelo servidor." : `Falha ao conectar (${response.status}).`);
    localStorage.setItem("omr-api-key", key);
    state.exams = await response.json();
    status.textContent = "Conectado. Chave salva neste navegador.";
    status.classList.add("connected");
    await reloadLists();
  } catch (error) {
    localStorage.removeItem("omr-api-key");
    status.textContent = error.message;
    showNotice(error.message, true);
  }
});

$("#exam-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const questions = Number(form.get("questions"));
  const choices = Number(form.get("choices"));
  const answerKey = state.answerDraft || [];
  const answeredCount = answerKey.reduce((total, answer, index) => total + (answer !== null || state.annulledDraft?.has(index) ? 1 : 0), 0);
  if (answerKey.length !== questions || answeredCount !== questions) {
    showNotice(`Faltam ${questions - answeredCount} questão(ões) no gabarito. Marque uma alternativa ou anule cada questão.`, true);
    return;
  }
  const finalKey = answerKey.map((choice, index) => state.annulledDraft?.has(index) ? null : choice);
  try {
    const response = await api(state.editingExamId ? `/v1/exams/${state.editingExamId}` : "/v1/exams", {
      method: state.editingExamId ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: form.get("title"), questions, choices, answer_key: finalKey, annulled_policy: form.get("annulled_policy") }),
    });
    const exam = await response.json();
    state.answerDraft = [];
    state.annulledDraft = new Set();
    await reloadLists();
    showNotice(`Avaliação “${exam.title}” ${state.editingExamId ? "atualizada" : "criada"}.`);
    state.editingExamId = null;
    $("#exam-submit").textContent = "Criar avaliação";
  } catch (error) {
    showNotice(error.message, true);
  }
});

function renderStudentDrafts() {
  const list = $("#student-draft-list");
  list.replaceChildren();
  if (!state.studentDrafts.length) {
    list.innerHTML = '<p class="empty-draft">Adicione os alunos da turma acima.</p>';
    return;
  }
  state.studentDrafts.forEach((student, index) => {
    const row = document.createElement("div");
    row.className = "student-draft-row";
    const copy = document.createElement("span");
    copy.textContent = `${student.call_number}. ${student.name}${student.registration ? ` · ${student.registration}` : ""}`;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "text-button danger-text";
    remove.textContent = "Remover";
    remove.addEventListener("click", () => { state.studentDrafts.splice(index, 1); renderStudentDrafts(); });
    row.append(copy, remove);
    list.append(row);
  });
}

$("#add-student").addEventListener("click", () => {
  const name = $("#new-student-name").value.trim();
  const callNumber = Number($("#new-student-call").value);
  const registration = $("#new-student-registration").value.trim() || null;
  if (!name || $("#new-student-call").value === "") return showNotice("Informe o nome e o número da chamada.", true);
  if (state.studentDrafts.some((student) => student.call_number === callNumber)) return showNotice("Esse número de chamada já foi adicionado.", true);
  state.studentDrafts.push({ name, call_number: callNumber, registration });
  state.studentDrafts.sort((a, b) => a.call_number - b.call_number);
  $("#new-student-name").value = "";
  $("#new-student-call").value = "";
  $("#new-student-registration").value = "";
  $("#new-student-name").focus();
  renderStudentDrafts();
});

$("#class-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const formElement = event.currentTarget;
  const form = new FormData(formElement);
  if (!state.studentDrafts.length) return showNotice("Adicione pelo menos um aluno à turma.", true);
  try {
    const response = await api(state.editingClassId ? `/v1/classes/${state.editingClassId}` : "/v1/classes", {
      method: state.editingClassId ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: form.get("name"), students: state.studentDrafts }),
    });
    const data = await response.json();
    state.studentDrafts = [];
    renderStudentDrafts();
    formElement.reset();
    await reloadLists();
    showNotice(`Turma “${data.name}” ${state.editingClassId ? "atualizada" : "cadastrada"} com ${data.student_count} alunos.`);
    state.editingClassId = null;
    $("#class-submit").textContent = "Cadastrar turma";
  } catch (error) {
    showNotice(error.message, true);
  }
});

async function downloadTemplate(format) {
  const examId = $("#template-exam").value;
  if (!examId) return showNotice("Selecione uma avaliação.", true);
  const selected = $("#print-size").value;
  const copies = ({ A4: 1, A5: 2, A6: 4, A7: 8, "12up": 12 })[selected] || 1;
  const size = "A4";
  if (copies > 1 && format === "png") return showNotice("Para repetir folhas e aproveitar uma A4, use PDF. PNG baixa uma folha individual.", true);
  try {
    const response = await api(`/v1/exams/${examId}/template?format=${format}&print_size=${size}&copies_per_a4=${copies}`);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `modelo-${copies > 1 ? `${copies}up` : size}.${format}`;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showNotice(copies > 1 ? `PDF com ${copies} folhas por A4 baixado. Imprima em tamanho real (100%).` : "Modelo A4 baixado. Imprima em tamanho real (100%).");
  } catch (error) {
    showNotice(error.message, true);
  }
}

$("#download-pdf").addEventListener("click", () => downloadTemplate("pdf"));
$("#download-png").addEventListener("click", () => downloadTemplate("png"));
$("#print-size").addEventListener("change", (event) => {
  const copies = ({ A4: 1, A5: 2, A6: 4, A7: 8, "12up": 12 })[event.currentTarget.value] || 1;
  $("#download-png").disabled = copies > 1;
  $("#print-scale-note").innerHTML = copies > 1
    ? `<strong>${copies} folhas na mesma A4 · PDF</strong><span>O sistema organiza as folhas para recorte. Imprima em 100%, sem “ajustar à página”. Os formatos reduzidos precisam de conferência de leitura em papel.</span>`
    : "<strong>Uma folha A4</strong><span>Imprima em 100%. O PNG é uma imagem de folha individual.</span>";
});

async function startCamera(deviceId = "") {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("Esta página precisa de HTTPS ou localhost para acessar a câmera.");
  if (state.stream) state.stream.getTracks().forEach((track) => track.stop());
  const video = $("#camera-preview");
  const videoConstraint = deviceId ? { deviceId: { exact: deviceId } } : { facingMode: { ideal: "environment" } };
  state.stream = await navigator.mediaDevices.getUserMedia({ video: videoConstraint, audio: false });
  video.srcObject = state.stream;
  $("#capture").disabled = false;
  const devices = await navigator.mediaDevices.enumerateDevices();
  const cameras = devices.filter((device) => device.kind === "videoinput");
  const select = $("#camera-list");
  select.replaceChildren();
  cameras.forEach((camera, index) => {
    const option = document.createElement("option");
    option.value = camera.deviceId;
    option.textContent = camera.label || `Câmera ${index + 1}`;
    select.append(option);
  });
  const activeDevice = state.stream.getVideoTracks()[0]?.getSettings().deviceId;
  if (activeDevice) {
    select.value = activeDevice;
    localStorage.setItem("omr-camera-device", activeDevice);
  }
  beginCameraGuidance();
}

$("#start-camera").addEventListener("click", async () => {
  try {
    await startCamera(localStorage.getItem("omr-camera-device") || "");
    showNotice("Câmera ativada.");
  } catch (error) {
    showNotice(error.message, true);
  }
});

$("#camera-list").addEventListener("change", async (event) => {
  localStorage.setItem("omr-camera-device", event.currentTarget.value);
  try { await startCamera(event.currentTarget.value); } catch (error) { showNotice(error.message, true); }
});

async function preflightFrame() {
  if (state.cameraBusy || state.captureLocked || !state.stream) return;
  const examId = state.phoneToken ? null : $("#scan-exam").value;
  if (!state.phoneToken && !examId) {
    $("#camera-status").textContent = "Selecione a avaliação para habilitar a orientação da câmera.";
    return;
  }
  const video = $("#camera-preview");
  if (!video.videoWidth || !video.videoHeight) return;
  state.cameraBusy = true;
  try {
    const width = Math.min(960, video.videoWidth);
    const scale = width / video.videoWidth;
    const sample = document.createElement("canvas");
    sample.width = width;
    sample.height = Math.round(video.videoHeight * scale);
    sample.getContext("2d").drawImage(video, 0, 0, sample.width, sample.height);
    const motionCanvas = document.createElement("canvas");
    motionCanvas.width = 96;
    motionCanvas.height = 128;
    motionCanvas.getContext("2d").drawImage(video, 0, 0, motionCanvas.width, motionCanvas.height);
    const pixels = motionCanvas.getContext("2d").getImageData(0, 0, motionCanvas.width, motionCanvas.height).data;
    let motion = null;
    if (state.lastMotion) {
      let difference = 0;
      for (let index = 0; index < pixels.length; index += 4) difference += Math.abs(pixels[index] - state.lastMotion[index]);
      motion = difference / (pixels.length / 4);
    }
    state.lastMotion = new Uint8ClampedArray(pixels);
    const frameBlob = await new Promise((resolve) => sample.toBlob(resolve, "image/jpeg", 0.62));
    if (!frameBlob) return;
    const form = new FormData();
    form.set("file", frameBlob, "preflight.jpg");
    let url;
    const headers = new Headers();
    if (state.phoneToken) url = `/v1/pairings/join/${encodeURIComponent(state.phoneToken)}/preflight`;
    else {
      url = `/v1/preflight?exam_id=${encodeURIComponent(examId)}`;
      headers.set("X-API-Key", apiKeyInput.value.trim());
    }
    const response = await fetch(url, { method: "POST", headers, body: form });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.error?.message || `Falha ao analisar prévia (${response.status}).`);
    const sharpEnough = Number(body.laplacian_variance) >= 30;
    const stable = body.all_markers_visible && sharpEnough && motion !== null && motion < 7;
    state.stableFrames = stable ? state.stableFrames + 1 : 0;
    const status = $("#camera-status");
    if (!body.all_markers_visible) {
      status.textContent = `Enquadre a folha inteira; marcadores visíveis: ${body.markers.length}/4.`;
      status.className = "camera-status warn";
    } else if (!sharpEnough) {
      status.textContent = "Quatro marcadores visíveis; aproxime ou aguarde o foco nítido.";
      status.className = "camera-status warn";
    } else if (!stable) {
      status.textContent = "Quatro marcadores e foco visíveis; mantenha o celular firme.";
      status.className = "camera-status warn";
    } else {
      status.textContent = `Imagem estável (${state.stableFrames}/3).`;
      status.className = "camera-status ready";
    }
    if (state.stableFrames >= 3 && !state.captureLocked) await captureCurrentFrame();
  } catch (error) {
    $("#camera-status").textContent = error.message;
    state.stableFrames = 0;
  } finally {
    state.cameraBusy = false;
  }
}

function beginCameraGuidance() {
  if (state.preflightTimer) clearInterval(state.preflightTimer);
  state.lastMotion = null;
  state.stableFrames = 0;
  state.captureLocked = false;
  $("#rearm-camera").disabled = true;
  state.preflightTimer = setInterval(preflightFrame, 750);
  preflightFrame();
}

function setSubmittedPreview(blob) {
  if (state.lastImageUrl) URL.revokeObjectURL(state.lastImageUrl);
  state.lastImageUrl = URL.createObjectURL(blob);
  const preview = $("#submitted-image");
  preview.src = state.lastImageUrl;
  preview.hidden = false;
}

async function submitScan(blob, filename) {
  const examId = $("#scan-exam").value;
  const classId = $("#scan-class").value;
  if (!examId || !classId) throw new Error("Selecione a avaliação e a turma antes de enviar.");
  setSubmittedPreview(blob);
  const body = new FormData();
  body.set("exam_id", examId);
  body.set("class_id", classId);
  body.set("file", blob, filename);
  const response = await api("/v1/scans", { method: "POST", body });
  state.currentScan = await response.json();
  await renderResult(state.currentScan);
  await refreshClassProgress();
}

$("#scan-file").addEventListener("change", async (event) => {
  const file = event.currentTarget.files?.[0];
  if (!file) return;
  try { await submitScan(file, file.name); showNotice("Imagem lida; confira todas as respostas antes de confirmar."); }
  catch (error) { showNotice(error.message, true); }
});

async function captureCurrentFrame() {
  if (state.captureLocked) return;
  state.captureLocked = true;
  $("#capture").disabled = true;
  $("#rearm-camera").disabled = false;
  const video = $("#camera-preview");
  const canvas = $("#capture-canvas");
  canvas.width = video.videoWidth;
  canvas.height = video.videoHeight;
  canvas.getContext("2d").drawImage(video, 0, 0);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.94));
  if (!blob) {
    state.captureLocked = false;
    $("#capture").disabled = false;
    throw new Error("Não foi possível capturar a imagem.");
  }
  try {
    if (state.phoneToken) {
      setSubmittedPreview(blob);
      const body = new FormData();
      body.set("file", blob, "captura-celular.jpg");
      const response = await fetch(`/v1/pairings/join/${encodeURIComponent(state.phoneToken)}/scans`, { method: "POST", body });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error?.message || `Falha HTTP ${response.status}.`);
      $("#scan-result").textContent = `${result.status} · Captura enviada ao computador para conferência.`;
      showNotice("Folha enviada. Confira o resultado no computador; toque em “Preparar próxima folha” para outra.");
    } else {
      await submitScan(blob, "captura.jpg");
      showNotice("Captura estável enviada. Confira todas as respostas antes de confirmar.");
    }
  } catch (error) {
    state.captureLocked = false;
    $("#capture").disabled = false;
    showNotice(error.message, true);
  }
}

$("#capture").addEventListener("click", async () => {
  try { await captureCurrentFrame(); }
  catch (error) { showNotice(error.message, true); }
});

$("#rearm-camera").addEventListener("click", () => {
  state.captureLocked = false;
  state.stableFrames = 0;
  state.lastMotion = null;
  $("#capture").disabled = false;
  $("#rearm-camera").disabled = true;
  $("#camera-status").textContent = "Enquadre a próxima folha inteira para iniciar outra captura.";
});

async function renderResult(result) {
  const holder = $("#scan-result");
  const student = result.student?.name || "Aluno não identificado";
  const summary = document.createElement("div");
  summary.className = "result-summary";
  summary.textContent = `${resultStatus(result)} · ${student} · chamada ${result.attendance?.value ?? "revisar"} · ${resultScore(result)}`;
  holder.replaceChildren(summary);
  $("#review-model-confirmed").checked = Boolean(result.model_confirmed);
  $("#review-complete-ambiguous").checked = Boolean(result.review_completed_with_ambiguous);
  $("#delete-scan").hidden = false;
  await loadOverlay(result);
  $("#review-form").hidden = false;
  await populateReview(result);
}

async function loadOverlay(result) {
  const image = $("#audit-overlay");
  if (state.lastOverlayUrl) URL.revokeObjectURL(state.lastOverlayUrl);
  state.lastOverlayUrl = null;
  image.hidden = true;
  if (!result.overlay_url) return;
  try {
    const response = await api(result.overlay_url);
    const blob = await response.blob();
    state.lastOverlayUrl = URL.createObjectURL(blob);
    image.src = state.lastOverlayUrl;
    image.hidden = false;
  } catch (error) {
    showNotice(`Imagem de auditoria indisponível: ${error.message}`, true);
  }
}

async function populateReview(result) {
  const classId = $("#scan-class").value;
  const studentsResponse = await api(`/v1/classes/${classId}/students`);
  const students = await studentsResponse.json();
  const studentSelect = $("#review-student");
  studentSelect.replaceChildren(new Option("Selecione o aluno", ""));
  students.forEach((student) => studentSelect.add(new Option(`${student.call_number} · ${student.name}`, student.id)));
  if (result.student?.id) studentSelect.value = result.student.id;

  const exam = state.exams.find((item) => item.id === $("#scan-exam").value);
  const choices = "ABCDE".slice(0, exam?.choices || 5);
  const list = $("#answer-review");
  list.replaceChildren();
  result.answers.forEach((answer) => {
    const row = document.createElement("label");
    row.className = "answer-row";
    const title = document.createElement("span");
    const stateLabel = { marcada: `Marcada ${answer.choice || ""}`, manual_marked: `Marcada ${answer.choice || ""}`, branco: "Em branco", multipla: "Rasura / mais de uma alternativa", duvidosa: "Marca duvidosa" }[answer.state] || "Conferir resposta";
    title.textContent = `Questão ${answer.question} · ${stateLabel}`;
    const select = document.createElement("select");
    select.dataset.question = answer.question;
    select.add(new Option("Em branco", ""));
    for (const choice of choices) select.add(new Option(choice, choice));
    select.add(new Option("Rasura / mais de uma alternativa", "MULTIPLE"));
    select.value = answer.state === "multipla" ? "MULTIPLE" : (answer.choice || "");
    row.append(title, select);
    list.append(row);
  });
}

function resultStatus(result) {
  return result.status === "reviewed" ? "Revisado" : "Aguardando revisão";
}
function resultScore(result) {
  return result.score?.value == null ? "Pendente" : `${result.score.value} / ${result.score.max}`;
}
async function refreshResultsTable() {
  const examId = $("#results-exam").value;
  const body = $("#results-table-body");
  if (!examId) { body.innerHTML = '<tr><td colspan="5">Selecione uma avaliação.</td></tr>'; return; }
  try {
    const response = await api(`/v1/exams/${examId}/results?format=json`);
    const data = await response.json();
    state.currentAnswerKey = data.answer_key || [];
    state.annulledPolicy = data.annulled_policy || "credit";
    body.replaceChildren();
    if (!data.results.length) { body.innerHTML = '<tr><td colspan="5">Ainda não há folhas enviadas para esta avaliação.</td></tr>'; return; }
    for (const result of data.results) {
      const row = document.createElement("tr");
      const values = [result.student?.call_number ?? "—", result.student?.name ?? "Aluno não identificado", result.student?.class_name ?? "—", resultStatus(result), resultScore(result)];
      for (const value of values) { const cell = document.createElement("td"); cell.textContent = String(value); row.append(cell); }
      body.append(row);
    }
  } catch (error) { showNotice(error.message, true); }
}

async function refreshClassProgress() {
  const examId = $("#scan-exam").value;
  const classId = $("#scan-class").value;
  const body = $("#class-progress-body");
  if (!examId || !classId) { body.innerHTML = '<tr><td colspan="4">Selecione a avaliação e a turma.</td></tr>'; return; }
  try {
    const [studentsResponse, resultsResponse] = await Promise.all([
      api(`/v1/classes/${classId}/students`), api(`/v1/exams/${examId}/results?format=json`),
    ]);
    const students = await studentsResponse.json();
    const data = await resultsResponse.json();
    state.currentAnswerKey = data.answer_key || [];
    state.annulledPolicy = data.annulled_policy || "credit";
    const scans = new Map(data.results.filter((item) => item.student?.class_name === state.classes.find((c) => c.id === classId)?.name).map((item) => [item.student.call_number, item]));
    body.replaceChildren();
    for (const student of students) {
      const result = scans.get(student.call_number);
      const row = document.createElement("tr");
      for (const value of [student.call_number, student.name, result ? resultStatus(result) : "Sem envio", result ? resultScore(result) : "—"]) {
        const cell = document.createElement("td"); cell.textContent = String(value); row.append(cell);
      }
      const actionCell = document.createElement("td");
      if (result) {
        const view = document.createElement("button"); view.type = "button"; view.className = "text-button"; view.textContent = "Ver respostas";
        view.addEventListener("click", () => showStudentAnswers(student, result));
        actionCell.append(view);
      } else actionCell.textContent = "—";
      row.append(actionCell);
      body.append(row);
    }
  } catch (error) { showNotice(error.message, true); }
}

let selectedProgressScan = null;
function showStudentAnswers(student, result) {
  selectedProgressScan = result;
  $("#student-answer-detail").hidden = false;
  $("#student-answer-title").textContent = `${student.call_number}. ${student.name} · ${resultStatus(result)}`;
  const grid = $("#student-answer-grid"); grid.replaceChildren();
  for (const answer of result.answers || []) {
    const item = document.createElement("div");
    const number = document.createElement("strong"); number.textContent = `Questão ${answer.question}`;
    const correctAnswer = state.currentAnswerKey[Number(answer.question) - 1];
    let stateText;
    if (correctAnswer === null) {
      item.className = state.annulledPolicy === "credit" ? "student-answer correct" : "student-answer excluded";
      stateText = state.annulledPolicy === "credit" ? "Questão anulada · ponto concedido" : "Questão anulada · fora do total";
    } else if (["multipla", "duvidosa"].includes(answer.state)) {
      item.className = "student-answer ambiguous";
      stateText = answer.state === "multipla" ? "Rasura · mais de uma alternativa" : "Marca duvidosa · precisa conferir";
    } else if (answer.state === "branco" || !answer.choice) {
      item.className = "student-answer blank";
      stateText = "Em branco · sem alternativa marcada";
    } else if (answer.choice === correctAnswer) {
      item.className = "student-answer correct";
      stateText = `Acertou · marcou ${answer.choice}`;
    } else {
      item.className = "student-answer incorrect";
      stateText = `Errou · marcou ${answer.choice}; correta: ${correctAnswer}`;
    }
    const value = document.createElement("span"); value.textContent = stateText;
    item.append(number, value); grid.append(item);
  }
  const image = $("#student-answer-image");
  image.hidden = true;
  if (result.overlay_url) api(result.overlay_url).then((response) => response.blob()).then((blob) => {
    if (selectedProgressScan?.scan_id !== result.scan_id) return;
    image.src = URL.createObjectURL(blob); image.hidden = false;
  }).catch((error) => showNotice(`Imagem da folha indisponível: ${error.message}`, true));
}

$("#close-student-answer").addEventListener("click", () => {
  $("#student-answer-detail").hidden = true;
});
$("#student-answer-image").addEventListener("click", (event) => {
  $("#image-zoom").src = event.currentTarget.src;
  $("#image-zoom-dialog").showModal();
});
$("#close-image-zoom").addEventListener("click", () => $("#image-zoom-dialog").close());
$("#edit-student-scan").addEventListener("click", async () => {
  if (!selectedProgressScan) return;
  try {
    const response = await api(`/v1/scans/${selectedProgressScan.scan_id}`);
    state.currentScan = await response.json();
    await renderResult(state.currentScan);
    $("#review-form").scrollIntoView({ behavior: "smooth", block: "start" });
    showNotice("Correção carregada. Confira a imagem e ajuste as alternativas; depois salve a revisão.");
  } catch (error) { showNotice(error.message, true); }
});
$("#delete-student-scan").addEventListener("click", async () => {
  if (!selectedProgressScan || !confirm("Apagar o envio deste aluno e a imagem de auditoria?")) return;
  try {
    await api(`/v1/scans/${selectedProgressScan.scan_id}`, { method: "DELETE" });
    selectedProgressScan = null;
    $("#student-answer-detail").hidden = true;
    await refreshClassProgress();
    await refreshResultsTable();
    showNotice("Envio e imagem de auditoria apagados.");
  } catch (error) { showNotice(error.message, true); }
});

$("#scan-exam").addEventListener("change", refreshClassProgress);
$("#scan-class").addEventListener("change", refreshClassProgress);
$("#refresh-results").addEventListener("click", refreshResultsTable);

$("#review-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.currentScan?.id) return;
  if (!event.currentTarget.reportValidity()) return;
  const submitButton = event.currentTarget.querySelector('button[type="submit"]');
  submitButton.disabled = true;
  const answers = {};
  document.querySelectorAll("#answer-review select").forEach((select) => {
    answers[select.dataset.question] = select.value || null;
  });
  try {
    const response = await api(`/v1/scans/${state.currentScan.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ student_id: $("#review-student").value, answers, model_confirmed: $("#review-model-confirmed").checked, complete_with_ambiguous: $("#review-complete-ambiguous").checked }),
    });
    state.currentScan = await response.json();
    await renderResult(state.currentScan);
    await refreshClassProgress();
    await refreshResultsTable();
    if (state.currentScan.status === "reviewed") {
      showNotice(`Revisão salva e concluída. Resultado: ${resultScore(state.currentScan)}.`);
    } else {
      const labels = { model_unconfirmed: "confirme o modelo", student_not_found: "selecione o aluno", ambiguous_mark: "resolva rasuras ou marque a opção para concluir mesmo assim", manual_answers_incomplete: "revise todas as questões" };
      const pending = (state.currentScan.review_reasons || []).map((reason) => labels[reason] || reason).join("; ");
      showNotice(`Alterações salvas, mas a revisão continua pendente: ${pending || "confira os dados da revisão"}.`, true);
    }
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    submitButton.disabled = false;
  }
});

$("#delete-scan").addEventListener("click", async () => {
  if (!state.currentScan?.id || !confirm("Apagar esta leitura e sua imagem de auditoria?")) return;
  try {
    const affectedExam = $("#scan-exam").value;
    await api(`/v1/scans/${state.currentScan.id}`, { method: "DELETE" });
    state.currentScan = null;
    $("#review-form").hidden = true;
    $("#delete-scan").hidden = true;
    $("#scan-result").textContent = "Leitura apagada. Envie outra imagem.";
    $("#audit-overlay").hidden = true;
    showNotice("Leitura e imagem de auditoria apagadas.");
    await refreshClassProgress();
    if ($("#results-exam").value === affectedExam) await refreshResultsTable();
  } catch (error) { showNotice(error.message, true); }
});

let pairingPoll = null;
$("#create-pairing").addEventListener("click", async () => {
  const examId = $("#scan-exam").value;
  const classId = $("#scan-class").value;
  const baseUrl = $("#pair-base-url").value.trim() || location.origin;
  if (!examId || !classId) return showNotice("Selecione uma avaliação e uma turma antes de gerar o QR.", true);
  try {
    const response = await api("/v1/pairings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ exam_id: examId, class_id: classId, base_url: baseUrl }),
    });
    state.pairing = { ...(await response.json()), examId, classId };
    state.pairSeen = new Set();
    $("#pairing-qr").src = state.pairing.qr_data_url;
    $("#pairing-link").href = state.pairing.join_url;
    $("#pairing-link").textContent = state.pairing.join_url;
    $("#pairing-result").hidden = false;
    $("#pair-results").replaceChildren();
    if (pairingPoll) clearInterval(pairingPoll);
    pairingPoll = setInterval(pollPairing, 1600);
    showNotice("Pareamento ativo por 10 minutos. Abra o QR no celular.");
  } catch (error) {
    showNotice(error.message, true);
  }
});

const jobElements = {
  sheets: { card: "#sheet-job-card", state: "#sheet-job-state", progress: "#sheet-job-progress", summary: "#sheet-job-summary", report: "#sheet-job-report", download: "#download-sheet-job", title: "#sheet-job-title" },
  scans: { card: "#scan-job-card", state: "#scan-job-state", progress: "#scan-job-progress", summary: "#scan-job-summary", report: "#scan-job-report", title: "#scan-job-title" },
};

function showJob(kind, job) {
  const ui = jobElements[kind];
  $(ui.card).hidden = false;
  const stateText = { queued: "Na fila", running: "Processando", complete: "Concluído", failed: "Falhou" }[job.status] || job.status;
  $(ui.state).textContent = stateText;
  $(ui.state).className = `job-state ${job.status}`;
  $(ui.progress).max = Math.max(1, job.total || 0);
  $(ui.progress).value = Math.min(job.progress || 0, Math.max(1, job.total || 0));
  if (ui.download) $(ui.download).disabled = !job.download_available;
  const rejected = job.report.filter((item) => item.state === "rejected" || item.code);
  const done = job.progress || 0;
  $(ui.summary).textContent = job.status === "complete"
    ? `${done} de ${job.total} itens processados · ${rejected.length} ocorrência(s) no relatório.`
    : job.status === "failed"
      ? (job.report[0]?.message || "O processamento não terminou.")
      : `${done} de ${job.total || "…"} itens processados.`;
  const list = document.createElement("ul");
  for (const item of job.report.slice(0, 60)) {
    const row = document.createElement("li");
    if (item.state === "rejected" || item.code) row.className = "report-error";
    const origin = item.file ? `${item.file}${item.page ? ` · página ${item.page}` : ""}` : `Linha ${item.row ?? "?"}`;
    const description = item.message || `${item.name || item.student?.name || "Folha"} · ${item.state || item.status || "processando"}`;
    row.textContent = `${origin}: ${description}`;
    list.append(row);
  }
  $(ui.report).replaceChildren(list);
  if (kind === "sheets") $("#sheet-job-title").textContent = job.kind === "sheet_batch" ? "Folhas personalizadas" : "Lote";
  if (job.status === "complete" || job.status === "failed") {
    if (state.jobPolls[kind]) clearInterval(state.jobPolls[kind]);
    state.jobPolls[kind] = null;
    if (kind === "scans" && job.status === "complete") {
      refreshClassProgress();
      refreshResultsTable();
    }
  }
}

for (const selector of ["#submitted-image", "#audit-overlay"]) {
  $(selector).addEventListener("click", (event) => {
    $("#image-zoom").src = event.currentTarget.src;
    $("#image-zoom-dialog").showModal();
  });
}

async function pollJob(kind) {
  const jobId = kind === "sheets" ? state.sheetJobId : state.scanJobId;
  if (!jobId) return;
  try {
    const response = await api(`/v1/jobs/${jobId}`);
    showJob(kind, await response.json());
  } catch (error) {
    showNotice(error.message, true);
    if (state.jobPolls[kind]) clearInterval(state.jobPolls[kind]);
  }
}

function watchJob(kind, jobId) {
  if (state.jobPolls[kind]) clearInterval(state.jobPolls[kind]);
  if (kind === "sheets") state.sheetJobId = jobId;
  else state.scanJobId = jobId;
  pollJob(kind);
  state.jobPolls[kind] = setInterval(() => pollJob(kind), 1100);
}

async function downloadJob(kind) {
  const jobId = kind === "sheets" ? state.sheetJobId : state.scanJobId;
  if (!jobId) return;
  try {
    const response = await api(`/v1/jobs/${jobId}/download`);
    const blob = await response.blob();
    const match = response.headers.get("content-disposition")?.match(/filename="([^"]+)"/);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = match?.[1] || (kind === "sheets" ? "gabaritos.pdf" : "relatorio.json");
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { showNotice(error.message, true); }
}

$("#batch-sheet-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const examId = $("#batch-exam").value;
  const classId = $("#batch-class").value;
  const roster = $("#batch-roster").files?.[0];
  if (!examId || (!classId && !roster)) return showNotice("Selecione a avaliação e uma turma cadastrada ou uma planilha.", true);
  if (classId && roster) return showNotice("Escolha a turma cadastrada ou remova a planilha selecionada.", true);
  const body = new FormData();
  if (classId) body.set("class_id", classId);
  else body.set("file", roster);
  body.set("output_format", $("#batch-output-format").value);
  body.set("copies_per_a4", $("#batch-copies").value);
  try {
    const response = await api(`/v1/exams/${examId}/sheets/batch`, { method: "POST", body });
    const job = await response.json();
    watchJob("sheets", job.job_id);
    showNotice(classId ? `Geração iniciada para ${job.valid_rows} aluno(s) da turma.` : `Lote aceito: ${job.valid_rows} folha(s) válida(s), ${job.error_count} ocorrência(s) para revisar.`);
  } catch (error) { showNotice(error.message, true); }
});
$("#batch-output-format").addEventListener("change", (event) => {
  const isSinglePdf = event.currentTarget.value === "pdf";
  $("#batch-copies").disabled = !isSinglePdf;
  if (!isSinglePdf) $("#batch-copies").value = "1";
});

$("#submit-scan-batch").addEventListener("click", async () => {
  const examId = $("#scan-batch-exam").value;
  const classId = $("#scan-batch-class").value;
  const files = Array.from($("#scan-batch-files").files || []);
  if (!examId || !classId || files.length === 0) return showNotice("Selecione avaliação, turma e pelo menos um arquivo.", true);
  const body = new FormData();
  body.set("exam_id", examId);
  body.set("class_id", classId);
  for (const file of files) body.append("files", file, file.name);
  try {
    const response = await api("/v1/scans/batch", { method: "POST", body });
    const job = await response.json();
    watchJob("scans", job.job_id);
    showNotice(`Lote recebido: ${job.file_count} arquivo(s) na fila.`);
  } catch (error) { showNotice(error.message, true); }
});

$("#scan-drop-zone").addEventListener("dragover", (event) => { event.preventDefault(); event.currentTarget.classList.add("dragging"); });
$("#scan-drop-zone").addEventListener("dragleave", (event) => { event.currentTarget.classList.remove("dragging"); });
$("#scan-drop-zone").addEventListener("drop", (event) => {
  event.preventDefault();
  const zone = event.currentTarget;
  zone.classList.remove("dragging");
  if (event.dataTransfer?.files?.length) {
    $("#scan-batch-files").files = event.dataTransfer.files;
    const title = zone.querySelector("strong");
    title.textContent = `${event.dataTransfer.files.length} arquivo(s) selecionado(s)`;
  }
});
$("#scan-batch-files").addEventListener("change", (event) => {
  const count = event.currentTarget.files?.length || 0;
  $("#scan-drop-zone strong").textContent = count ? `${count} arquivo(s) selecionado(s)` : "Arraste os arquivos ou clique para selecionar";
});

$("#download-sheet-job").addEventListener("click", () => downloadJob("sheets"));
$("#delete-sheet-job").addEventListener("click", async () => {
  if (!state.sheetJobId || !confirm("Apagar o arquivo e os QR individuais deste lote?")) return;
  try {
    await api(`/v1/jobs/${state.sheetJobId}`, { method: "DELETE" });
    state.sheetJobId = null;
    $("#sheet-job-card").hidden = true;
    showNotice("Lote apagado.");
  } catch (error) { showNotice(error.message, true); }
});

async function exportResults(format) {
  const examId = $("#results-exam").value;
  if (!examId) return showNotice("Selecione uma avaliação.", true);
  try {
    const response = await api(`/v1/exams/${examId}/results?format=${format}`);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `resultados-${examId}.${format}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { showNotice(error.message, true); }
}
$("#export-results-pdf").addEventListener("click", () => exportResults("pdf"));
$("#export-results-json").addEventListener("click", () => exportResults("json"));
$("#export-results-csv").addEventListener("click", () => exportResults("csv"));

async function pollPairing() {
  if (!state.pairing) return;
  try {
    const response = await api(`/v1/pairings/${state.pairing.id}`);
    const pairing = await response.json();
    for (const scan of pairing.scans) {
      if (state.pairSeen.has(scan.id)) continue;
      state.pairSeen.add(scan.id);
      const row = document.createElement("li");
      row.textContent = `${scan.student?.name || "Aluno para revisar"} · ${scan.status}`;
      $("#pair-results").append(row);
      $("#scan-exam").value = state.pairing.examId;
      $("#scan-class").value = state.pairing.classId;
      state.currentScan = scan;
      await renderResult(scan);
      await refreshClassProgress();
    }
    if (pairing.expires_in_seconds === 0) showNotice("Pareamento expirado; gere outro QR.", true);
  } catch (error) {
    showNotice(error.message, true);
    if (pairingPoll) clearInterval(pairingPoll);
  }
}

function initPhoneMode() {
  if (!state.phoneToken) return;
  document.body.classList.add("phone-mode");
  $("#panel-scan").classList.add("active");
  $("#start-camera").textContent = "Ativar câmera do celular";
  $("#scan-exam").closest("label").hidden = true;
  $("#scan-class").closest("label").hidden = true;
  $("#review-form").hidden = true;
  $("#scan-result").textContent = "Aponte para a folha inteira. A captura começa quando os quatro marcadores e uma imagem estável forem detectados.";
  showNotice("Pareamento temporário ativo. Permita a câmera para começar.");
}

initPhoneMode();
