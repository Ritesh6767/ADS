const chatForm = document.querySelector("#chat-form");
const chatInput = document.querySelector("#chat-input");
const chatMessages = document.querySelector("#chat-messages");
const fileInput = document.querySelector("#report-file");
const fileButton = document.querySelector("#choose-file");
const fileStatus = document.querySelector("#file-status");
const dropzone = document.querySelector("#dropzone");
const loadSampleBtn = document.querySelector("#load-sample-btn");
const fabChat = document.querySelector("#fab-chat");
const accountDialog = document.querySelector("#account-dialog");
const accountOpen = document.querySelector("#account-open");
const accountMessage = document.querySelector("#account-message");
const accountForms = document.querySelector("#account-forms");
const accountSignedIn = document.querySelector("#account-signed-in");
const accountEmail = document.querySelector("#account-email");
const clearChatHistoryButton = document.querySelector("#clear-chat-history");
const reportDashboard = document.querySelector("#report-dashboard");
const reportList = document.querySelector("#report-list");
const reportCount = document.querySelector("#report-count");
const activeSummary = document.querySelector("#active-summary");
const chatReport = document.querySelector("#chat-report");
const hfConsent = document.querySelector("#hf-consent");
const reportStorageConsent = document.querySelector("#report-storage-consent");

let csrfToken = "";

// Chat message UI
function addMessage(text, className) {
  const message = document.createElement("div");
  message.className = `message ${className}`;
  message.textContent = text;
  chatMessages.append(message);
  chatMessages.scrollTop = chatMessages.scrollHeight;
  return message;
}

function addSources(sources = []) {
  if (!sources || !sources.length) return;
  const list = document.createElement("div");
  list.className = "message-sources";
  const heading = document.createElement("strong");
  heading.textContent = "Clinical Sources";
  list.append(heading);
  for (const [index, source] of sources.entries()) {
    const link = document.createElement("a");
    link.href = source.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = `[${index + 1}] ${source.title}`;
    list.append(link);
  }
  chatMessages.append(list);
  chatMessages.scrollTop = chatMessages.scrollHeight;
}

async function readApiResponse(response) {
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error || "The server could not process this request.");
  }
  return result;
}

async function apiRequest(path, options = {}) {
  if (!csrfToken) {
    const tokenResponse = await fetch("/api/csrf");
    const tokenResult = await readApiResponse(tokenResponse);
    csrfToken = tokenResult.token;
  }
  const headers = new Headers(options.headers || {});
  headers.set("X-CSRFToken", csrfToken);
  const response = await fetch(path, { ...options, headers });
  return readApiResponse(response);
}

function updateAccount(user) {
  const signedIn = user && user.authenticated === true;
  accountOpen.textContent = signedIn ? (user.email.split("@")[0] || "Account") : "Account / Sign In";
  accountForms.hidden = signedIn;
  accountSignedIn.hidden = !signedIn;
  accountEmail.textContent = signedIn ? user.email : "";
}

async function loadChatHistory() {
  try {
    const response = await fetch("/api/chat/history");
    const result = await readApiResponse(response);
    chatMessages.replaceChildren();

    if (!result.entries || result.entries.length === 0) {
      const welcome = document.createElement("div");
      welcome.className = "message assistant-message";
      welcome.textContent = "Hello! Upload your report or ask me questions about your health, lab tests, or biomarkers.";
      chatMessages.append(welcome);
    } else {
      for (const entry of result.entries) {
        addMessage(entry.question, "user-message");
        addMessage(entry.answer, "assistant-message");
        addSources(entry.sources);
      }
    }
  } catch (error) {
    console.warn("Could not load chat history:", error.message);
  }
}

async function refreshAccount() {
  try {
    const response = await fetch("/api/me");
    const user = await readApiResponse(response);
    updateAccount(user);
    if (user.authenticated) {
      await loadChatHistory();
      await loadReportHistory();
    }
  } catch (error) {
    console.warn("Could not check account:", error.message);
  }
}

// Render individual report with DrKhan-style biomarker cards & explanations
function renderReport(report) {
  const container = document.createElement("div");
  container.className = "biomarkers-grid";

  if (activeSummary && report.summary) {
    activeSummary.textContent = report.summary;
  }

  if (report.results && report.results.length) {
    for (const item of report.results) {
      const card = document.createElement("article");
      const flagClass = item.flag ? `flag-${item.flag}` : "flag-within";
      card.className = `biomarker-card ${flagClass}`;

      const exp = item.explanation || {};
      const category = exp.category || "Clinical Biomarker";
      const statusTitle = item.flag ? item.flag.toUpperCase() : "NORMAL";
      const statusClass = item.flag ? `status-${item.flag}` : "status-within";

      // Top line
      const topline = document.createElement("div");
      topline.className = "biomarker-topline";
      topline.innerHTML = `
        <div class="biomarker-title-area">
          <span class="biomarker-name">${item.name}</span>
          <span class="biomarker-category">${category}</span>
        </div>
        <span class="biomarker-status-pill ${statusClass}">${statusTitle}</span>
      `;

      // Metrics row
      const metricsRow = document.createElement("div");
      metricsRow.className = "biomarker-metrics-row";
      metricsRow.innerHTML = `
        <div>
          <span class="metric-highlight">${item.value}</span>
          <span class="metric-unit">${item.unit || ""}</span>
        </div>
        <div class="metric-range">
          Standard Reference Range: <strong>${item.referenceLow} – ${item.referenceHigh} ${item.unit || ""}</strong>
        </div>
      `;

      // Visual range slider
      const slider = document.createElement("div");
      slider.className = "biomarker-slider";
      const span = item.referenceHigh - item.referenceLow;
      let pos = 50;
      if (item.value < item.referenceLow) pos = 6;
      else if (item.value > item.referenceHigh) pos = 94;
      else if (span > 0) pos = 12 + ((item.value - item.referenceLow) / span) * 76;

      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 100 12");
      svg.setAttribute("preserveAspectRatio", "none");
      svg.style.width = "100%";
      svg.style.height = "14px";
      svg.style.borderRadius = "6px";
      svg.style.overflow = "hidden";

      const lowRect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      lowRect.setAttribute("x", "0");
      lowRect.setAttribute("y", "2");
      lowRect.setAttribute("width", "12");
      lowRect.setAttribute("height", "8");
      lowRect.setAttribute("fill", "#fbbf24");
      lowRect.setAttribute("opacity", "0.4");

      const normRect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      normRect.setAttribute("x", "12");
      normRect.setAttribute("y", "2");
      normRect.setAttribute("width", "76");
      normRect.setAttribute("height", "8");
      normRect.setAttribute("fill", "#10b981");
      normRect.setAttribute("opacity", "0.6");

      const highRect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      highRect.setAttribute("x", "88");
      highRect.setAttribute("y", "2");
      highRect.setAttribute("width", "12");
      highRect.setAttribute("height", "8");
      highRect.setAttribute("fill", "#f43f5e");
      highRect.setAttribute("opacity", "0.4");

      const marker = document.createElementNS("http://www.w3.org/2000/svg", "line");
      marker.setAttribute("x1", String(pos));
      marker.setAttribute("x2", String(pos));
      marker.setAttribute("y1", "0");
      marker.setAttribute("y2", "12");
      marker.setAttribute("stroke", "#ffffff");
      marker.setAttribute("stroke-width", "3");

      svg.append(lowRect, normRect, highRect, marker);
      slider.append(svg);

      // Plain language explanation card (DrKhan.ai inspired)
      const explanationBlock = document.createElement("div");
      explanationBlock.className = "clinical-explanation";

      const whatIsIt = exp.description || `Clinical biomarker test for ${item.name}.`;
      const clinicalMeaning = exp.meaning || "Values need evaluation alongside patient context.";
      const lifestyleAdvice = exp.lifestyle || "Maintain healthy nutrition, balanced hydration, and regular exercise.";
      const questionForDoctor = exp.doctorQuestion || `What does this reading indicate for my general health?`;

      explanationBlock.innerHTML = `
        <div class="explanation-row">
          <strong>What it is:</strong>
          <span class="explanation-desc">${whatIsIt}</span>
        </div>
        <div class="explanation-row">
          <strong>Clinical Meaning:</strong>
          <span class="explanation-desc">${clinicalMeaning}</span>
        </div>
        <div class="explanation-row">
          <strong>Lifestyle & Next Steps:</strong>
          <span class="explanation-desc">${lifestyleAdvice}</span>
        </div>
        <div class="explanation-row">
          <strong>Ask Your Doctor:</strong>
          <span class="explanation-desc" style="color:#38bdf8; font-style:italic;">"${questionForDoctor}"</span>
        </div>
      `;

      card.append(topline, metricsRow, slider, explanationBlock);
      container.append(card);
    }
  } else {
    const empty = document.createElement("p");
    empty.style.color = "var(--text-muted)";
    empty.style.padding = "20px";
    empty.textContent = "No numeric biomarkers with explicit reference ranges could be automatically recognized.";
    container.append(empty);
  }

  return container;
}

async function loadReportHistory() {
  try {
    const response = await fetch("/api/reports");
    const result = await readApiResponse(response);
    reportDashboard.hidden = false;
    reportList.replaceChildren();
    chatReport.replaceChildren(new Option("General query (no report)", ""));

    if (result.reports && result.reports.length > 0) {
      reportCount.textContent = `${result.reports.length} Report${result.reports.length > 1 ? "s" : ""}`;
      for (const report of result.reports) {
        reportList.append(renderReport(report));
        const opt = new Option(`${report.filename} · ${new Date(report.createdAt).toLocaleDateString()}`, report.id);
        chatReport.add(opt);
      }
      chatReport.value = String(result.reports[0].id);
    }
  } catch (error) {
    console.warn("Could not load report history:", error.message);
  }
}

// Upload processor
async function processReportUpload(file) {
  if (!file) return;

  fileButton.disabled = true;
  fileStatus.textContent = `Analyzing ${file.name} in real-time...`;

  try {
    const formData = new FormData();
    formData.append("report", file);
    const result = await apiRequest("/api/reports", { method: "POST", body: formData });
    
    fileStatus.textContent = `✓ ${result.message || "Report analyzed successfully!"}`;
    
    // Display dashboard immediately
    reportDashboard.hidden = false;
    reportList.replaceChildren();
    if (result.report) {
      reportList.append(renderReport(result.report));
      const opt = new Option(`${result.report.filename} (Current)`, result.report.id, true, true);
      chatReport.add(opt);
      chatReport.value = String(result.report.id);
    }
    
    reportDashboard.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    fileStatus.textContent = `Error: ${error.message}`;
    if (error.message.includes("Authentication required") || error.message.includes("401")) {
      accountDialog.showModal();
    }
  } finally {
    fileButton.disabled = false;
    fileInput.value = "";
  }
}

// Event Listeners
fileButton.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  if (fileInput.files.length) processReportUpload(fileInput.files[0]);
});

// Drag & drop support
dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("drag-over");
});

dropzone.addEventListener("dragleave", () => {
  dropzone.classList.remove("drag-over");
});

dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("drag-over");
  if (e.dataTransfer.files.length) {
    processReportUpload(e.dataTransfer.files[0]);
  }
});

// Load sample PDF button
if (loadSampleBtn) {
  loadSampleBtn.addEventListener("click", async () => {
    try {
      fileStatus.textContent = "Fetching sample test report...";
      const res = await fetch("/sample_medical_report.pdf");
      const blob = await res.blob();
      const file = new File([blob], "sample_medical_report.pdf", { type: "application/pdf" });
      await processReportUpload(file);
    } catch (err) {
      fileStatus.textContent = "Could not load sample PDF directly. Use 'Browse Computer' to select sample_medical_report.pdf from the workspace.";
    }
  });
}

// FAB Chat Button
if (fabChat) {
  fabChat.addEventListener("click", () => {
    document.querySelector("#chat-section").scrollIntoView({ behavior: "smooth" });
    chatInput.focus();
  });
}

// Account Dialog
accountOpen.addEventListener("click", () => {
  accountMessage.textContent = "";
  accountDialog.showModal();
});
document.querySelector("#account-close").addEventListener("click", () => accountDialog.close());
accountDialog.addEventListener("click", (e) => {
  if (e.target === accountDialog) accountDialog.close();
});

// Account forms
async function submitAuth(e, url) {
  e.preventDefault();
  const form = e.currentTarget;
  accountMessage.textContent = "Processing...";
  try {
    const data = Object.fromEntries(new FormData(form));
    const result = await apiRequest(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    updateAccount(result);
    accountMessage.textContent = "Success!";
    accountDialog.close();
    await loadChatHistory();
    await loadReportHistory();
  } catch (err) {
    accountMessage.textContent = err.message;
  }
}

document.querySelector("#login-form").addEventListener("submit", (e) => submitAuth(e, "/api/login"));
document.querySelector("#register-form").addEventListener("submit", (e) => submitAuth(e, "/api/register"));
document.querySelector("#logout-button").addEventListener("click", async () => {
  await apiRequest("/api/logout", { method: "POST" });
  updateAccount({ authenticated: false });
  accountDialog.close();
  reportDashboard.hidden = true;
});

// Chat submit
chatForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const query = chatInput.value.trim();
  if (!query) return;

  addMessage(query, "user-message");
  chatInput.value = "";
  const sendBtn = chatForm.querySelector('button[type="submit"]');
  sendBtn.disabled = true;

  try {
    const res = await apiRequest("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: query,
        reportId: chatReport.value ? Number(chatReport.value) : null,
        externalProcessingConsent: hfConsent.checked,
      }),
    });
    addMessage(res.answer, "assistant-message");
    addSources(res.sources);
  } catch (err) {
    addMessage(`Dr. MediScan note: ${err.message}`, "assistant-message");
    if (err.message.includes("Authentication required") || err.message.includes("401")) {
      accountDialog.showModal();
    }
  } finally {
    sendBtn.disabled = false;
    chatInput.focus();
  }
});

if (clearChatHistoryButton) {
  clearChatHistoryButton.addEventListener("click", async () => {
    try {
      await apiRequest("/api/chat/history", { method: "DELETE" });
      chatMessages.replaceChildren();
      const msg = document.createElement("div");
      msg.className = "message assistant-message";
      msg.textContent = "Chat history cleared. How can I help you today?";
      chatMessages.append(msg);
    } catch (err) {
      console.warn("Could not clear chat:", err.message);
    }
  });
}

// Initial start
refreshAccount();
