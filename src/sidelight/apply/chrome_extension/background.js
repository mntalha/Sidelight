// Sidelight's extension: Autofill in the tab you're looking at.
//
// A relay between Sidelight, the app on this computer (reached through its native messaging host,
// com.sidelight.bridge, which only Sidelight's extension may start), and the tab in front of the browser window you
// used last, over the Chrome DevTools Protocol (chrome.debugger). Sidelight reads the application form there and,
// once you click Fill in Sidelight, fills it in; it never submits and never navigates.
//
// The extension attaches to a tab only while Sidelight reads or fills it (the browser shows its "started debugging
// this browser" bar meanwhile), and lets go as soon as Sidelight is done, after a minute without a command, when
// Sidelight quits, or when you click Cancel on the bar. It talks to nothing but Sidelight, relays only the commands
// Sidelight uses, and keeps nothing.

const HOST = "com.sidelight.bridge";
const PROTOCOL_VERSION = "1.3";
const IDLE_MS = 60 * 1000;
const RETRY_FIRST_MS = 1000;
const RETRY_MAX_MS = 60 * 1000;
const TOP = "tab-"; // Sidelight's name for a tab, and for its top session: "tab-<tab id>"

// What Sidelight may run in a tab it's attached to (the browser-wide Target calls are answered here, below).
const RELAYED = new Set([
  "DOM.setFileInputFiles",
  "Emulation.setFocusEmulationEnabled",
  "Input.insertText",
  "Page.bringToFront",
  "Page.createIsolatedWorld",
  "Page.getFrameTree",
  "Runtime.evaluate",
  "Target.detachFromTarget",
  "Target.setAutoAttach",
]);

let port = null;
let hostUp = false; // the native messaging host is running
let sidelight = false; // and Sidelight is connected to it
let problem = ""; // why the host couldn't be started
let retryMs = RETRY_FIRST_MS;
let retryTimer = null;
let nextTry = 0;
const attached = new Set(); // the tabs the debugger is attached to
const allowed = new Set(); // the tabs Sidelight may work in: each was the tab in front when Sidelight first asked
const children = new Map(); // a frame's session -> {tabId, parent: the session it's attached under, "" for the tab}
let pending = 0;
let idleTimer = null;

// ---- the connection to Sidelight ---------------------------------------------------------------------------------

function connect() {
  if (port) return;
  clearTimeout(retryTimer);
  retryTimer = null;
  let current;
  try {
    current = chrome.runtime.connectNative(HOST);
  } catch (error) {
    problem = messageOf(error);
    showState();
    retryLater();
    return;
  }
  port = current;
  current.onMessage.addListener(fromHost);
  current.onDisconnect.addListener(() => {
    if (port !== current) return;
    problem = chrome.runtime.lastError ? chrome.runtime.lastError.message : "";
    port = null;
    hostUp = false;
    sidelightGone();
    retryLater();
  });
}

function retryLater() {
  if (retryTimer) return;
  nextTry = Date.now() + retryMs;
  retryTimer = setTimeout(() => {
    retryTimer = null;
    connect();
  }, retryMs);
  retryMs = Math.min(retryMs * 2, RETRY_MAX_MS);
}

function wake() {
  if (!port && Date.now() >= nextTry) connect();
}

function post(message) {
  if (!port) return;
  try {
    port.postMessage(message);
  } catch (error) {
    // the host went away: onDisconnect says so
  }
}

function fromHost(message) {
  if (!message || typeof message !== "object") return;
  hostUp = true;
  problem = "";
  retryMs = RETRY_FIRST_MS;
  if (message.type === "bridge") {
    if (message.sidelight && !sidelight) {
      sidelight = true;
      hello();
    } else if (!message.sidelight && sidelight) {
      sidelightGone();
    }
    showState();
  } else if (message.type === "cdp" && sidelight) {
    handle(message);
  } else if (message.type === "release") {
    detachAll();
  }
}

async function hello() {
  let focused = false;
  try {
    focused = Boolean((await chrome.windows.getLastFocused()).focused);
  } catch (error) {
    focused = false;
  }
  post({type: "hello", version: chrome.runtime.getManifest().version, browser: browserName(), focused});
}

function sidelightGone() {
  sidelight = false;
  detachAll();
  showState();
}

function browserName() {
  const brands = ((navigator.userAgentData && navigator.userAgentData.brands) || []).map((item) => item.brand);
  const names = [["Microsoft Edge", "Edge"], ["Brave", "Brave"], ["Opera", "Opera"], ["Vivaldi", "Vivaldi"],
    ["Google Chrome", "Chrome"], ["Chromium", "Chromium"]];
  for (const [brand, name] of names) {
    if (brands.includes(brand)) return name;
  }
  return "Chrome";
}

function showState() {
  let text = "";
  let color = "#5f6368";
  let title = "Autofill this application with Sidelight";
  if (sidelight) {
    text = "on";
    color = "#1e8e3e";
  } else if (hostUp) {
    text = "off";
    title = "Sidelight isn't running. Start Sidelight, then click here on a job application.";
  } else if (problem) {
    text = "!";
    color = "#d93025";
    title = "Sidelight can't be reached on this computer. In Sidelight: Settings → Apply → Set up Autofill in my " +
      `browser. (${problem})`;
  }
  chrome.action.setBadgeText({text});
  chrome.action.setBadgeBackgroundColor({color});
  chrome.action.setTitle({title});
}

// ---- the tab Sidelight reads and fills -------------------------------------------------------------------------

async function handle(message) {
  const {id} = message;
  pending += 1;
  clearTimeout(idleTimer);
  let reply;
  try {
    const params = message.params && typeof message.params === "object" ? message.params : {};
    const result = await run(String(message.method || ""), params, String(message.sessionId || ""));
    reply = {type: "result", id, result: result || {}};
  } catch (error) {
    reply = {type: "result", id, error: {message: messageOf(error)}};
  } finally {
    pending -= 1;
    idleLater();
  }
  post(reply);
}

async function run(method, params, sessionId) {
  if (!sessionId) {
    if (method === "Target.getTargets") return {targetInfos: await frontTab()};
    if (method === "Target.attachToTarget") return {sessionId: await attach(await permitted(params.targetId))};
    if (method === "Target.getTargetInfo") return {targetInfo: await infoOf(await permitted(params.targetId))};
    if (method === "Target.detachFromTarget") {
      await detachSession(String(params.sessionId || ""));
      return {};
    }
  } else if (RELAYED.has(method)) {
    if (method === "Target.setAutoAttach") params = {...params, flatten: true};
    return chrome.debugger.sendCommand(debuggee(sessionId), method, params);
  }
  throw new Error(`${method} isn't available through Sidelight's extension`);
}

async function frontTab() {
  let window;
  try {
    window = await chrome.windows.getLastFocused({populate: true});
  } catch (error) {
    return [];
  }
  const tab = (window.tabs || []).find((item) => item.active);
  if (!tab || tab.id === undefined || tab.id < 0) return [];
  return [{targetId: TOP + tab.id, type: "page", title: tab.title || "", url: tab.url || "", attached: attached.has(tab.id)}];
}

// Sidelight works only in the tab in front, and then in that tab still (it fills what it read there, also after
// another tab came to the front meanwhile): never in a tab the user didn't have in front for it.
async function permitted(targetId) {
  const tabId = tabOf(targetId);
  if (!allowed.has(tabId)) {
    const front = await frontTab();
    if (!front.some((target) => target.targetId === TOP + tabId)) {
      throw new Error("Sidelight works only in the tab in front");
    }
    allowed.add(tabId);
  }
  return tabId;
}

function tabOf(targetId) {
  const match = /^tab-(\d+)$/.exec(String(targetId || ""));
  if (!match) throw new Error("There's no such tab");
  return Number(match[1]);
}

async function infoOf(tabId) {
  const tab = await chrome.tabs.get(tabId);
  return {targetId: TOP + tabId, type: "page", title: tab.title || "", url: tab.url || "", attached: attached.has(tabId)};
}

async function attach(tabId) {
  // A fresh session each time, as the DevTools Protocol gives one: the tab's frames are reported to it again.
  await chrome.tabs.get(tabId); // fails when the tab was closed
  await detachTab(tabId);
  try {
    await chrome.debugger.attach({tabId}, PROTOCOL_VERSION);
  } catch (error) {
    if (!/already attached/i.test(messageOf(error))) throw error;
    // Still attached from before the extension restarted, or still letting go.
    try {
      await chrome.debugger.detach({tabId});
    } catch (ignored) {
      // it went meanwhile
    }
    await chrome.debugger.attach({tabId}, PROTOCOL_VERSION);
  }
  attached.add(tabId);
  return TOP + tabId;
}

function debuggee(sessionId) {
  if (sessionId.startsWith(TOP)) {
    const tabId = tabOf(sessionId);
    if (!attached.has(tabId)) throw new Error("Sidelight let go of that tab");
    return {tabId};
  }
  const child = children.get(sessionId);
  if (!child) throw new Error("That frame isn't there anymore");
  return {tabId: child.tabId, sessionId};
}

async function detachSession(sessionId) {
  if (sessionId.startsWith(TOP)) {
    await detachTab(tabOf(sessionId));
    return;
  }
  const child = children.get(sessionId);
  if (!child) return;
  children.delete(sessionId);
  const parent = child.parent ? {tabId: child.tabId, sessionId: child.parent} : {tabId: child.tabId};
  await chrome.debugger.sendCommand(parent, "Target.detachFromTarget", {sessionId});
}

async function detachTab(tabId) {
  if (!attached.has(tabId)) return;
  forget(tabId);
  try {
    await chrome.debugger.detach({tabId});
  } catch (error) {
    // already gone
  }
}

async function detachAll() {
  clearTimeout(idleTimer);
  idleTimer = null;
  for (const tabId of [...attached]) await detachTab(tabId);
}

function forget(tabId) {
  attached.delete(tabId);
  for (const [sessionId, child] of children) {
    if (child.tabId === tabId) children.delete(sessionId);
  }
}

function idleLater() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    if (pending === 0) detachAll();
    else idleLater();
  }, IDLE_MS);
}

function messageOf(error) {
  return String((error && error.message) || error);
}

chrome.debugger.onEvent.addListener((source, method, params) => {
  const tabId = source.tabId;
  if (tabId === undefined || !attached.has(tabId)) return;
  if (method === "Target.attachedToTarget" && params && params.sessionId) {
    children.set(params.sessionId, {tabId, parent: source.sessionId || ""});
  } else if (method === "Target.detachedFromTarget" && params && params.sessionId) {
    children.delete(params.sessionId);
  }
  post({type: "event", method, params: params || {}, sessionId: source.sessionId || TOP + tabId});
});

chrome.debugger.onDetach.addListener((source, reason) => {
  const tabId = source.tabId;
  if (tabId === undefined || !attached.has(tabId)) return;
  forget(tabId);
  post({type: "event", method: "Inspector.detached", params: {reason}, sessionId: TOP + tabId});
});

// ---- the toolbar button, and waking up -------------------------------------------------------------------------

chrome.action.onClicked.addListener(() => {
  if (sidelight) {
    post({type: "autofill"});
    return;
  }
  connect();
  showState();
});

chrome.windows.onFocusChanged.addListener((windowId) => {
  if (sidelight && windowId !== chrome.windows.WINDOW_ID_NONE) post({type: "focus"});
});

chrome.runtime.onStartup.addListener(wake);
chrome.runtime.onInstalled.addListener(wake);
chrome.tabs.onActivated.addListener(wake);
chrome.tabs.onRemoved.addListener((tabId) => allowed.delete(tabId));

showState();
connect();
