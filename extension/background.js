const NATIVE_HOST = "com.fadielnajjar.subtitledownloader";

let state = {
  running: false,
  log: [],
  status: "Ready.",
};

let port = null;

function broadcast() {
  chrome.runtime.sendMessage({ type: "state", state }).catch(() => {});
}

function appendLog(line) {
  state.log.push(line);
  if (state.log.length > 2000) state.log.shift();
  broadcast();
}

function startDownload(url, fallbackLangs) {
  if (state.running) return;
  state.running = true;
  state.log = [];
  state.status = "Downloading subtitles...";
  broadcast();

  try {
    port = chrome.runtime.connectNative(NATIVE_HOST);
  } catch (e) {
    state.running = false;
    state.status = "Failed to start native host: " + e.message;
    broadcast();
    return;
  }

  port.onMessage.addListener((msg) => {
    if (msg.type === "log") {
      appendLog(msg.text);
    } else if (msg.type === "error") {
      appendLog("Error: " + msg.text);
    } else if (msg.type === "done") {
      state.running = false;
      state.status =
        msg.returncode === 0
          ? "Done. Converted " + msg.converted + " file(s)."
          : "Failed. See log above for details.";
      broadcast();
      if (port) port.disconnect();
      port = null;
    }
  });

  port.onDisconnect.addListener(() => {
    if (state.running) {
      state.running = false;
      const err = chrome.runtime.lastError;
      state.status =
        "Native host disconnected" +
        (err ? ": " + err.message : "") +
        ". Did you run install_native_host.sh with this extension's ID?";
      broadcast();
    }
    port = null;
  });

  port.postMessage({ action: "download", url, fallback_langs: fallbackLangs });
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message.action === "download") {
    startDownload(message.url, message.fallbackLangs);
    sendResponse({ ok: true });
  } else if (message.action === "getState") {
    sendResponse({ state });
  }
  return true;
});
