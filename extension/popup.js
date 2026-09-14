const urlInput = document.getElementById("url");
const fallbackInput = document.getElementById("fallbackLangs");
const downloadBtn = document.getElementById("downloadBtn");
const statusEl = document.getElementById("status");
const logEl = document.getElementById("log");

function renderState(state) {
  statusEl.textContent = state.status;
  logEl.textContent = state.log.join("\n");
  logEl.scrollTop = logEl.scrollHeight;
  downloadBtn.disabled = state.running;
}

// Pre-fill the URL from the active tab if it looks like a YouTube
// playlist or video page.
chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
  const tab = tabs[0];
  if (tab && tab.url && /youtube\.com\/(watch|playlist)/.test(tab.url)) {
    urlInput.value = tab.url;
  }
});

chrome.runtime.sendMessage({ action: "getState" }, (response) => {
  if (response && response.state) renderState(response.state);
});

chrome.runtime.onMessage.addListener((message) => {
  if (message.type === "state") renderState(message.state);
});

downloadBtn.addEventListener("click", () => {
  const url = urlInput.value.trim();
  if (!url) {
    statusEl.textContent = "Paste a playlist URL first.";
    return;
  }
  const fallbackLangs = fallbackInput.value.trim() || "en";
  chrome.runtime.sendMessage({ action: "download", url, fallbackLangs });
});
