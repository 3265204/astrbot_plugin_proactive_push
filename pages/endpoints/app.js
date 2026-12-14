import { connected, createSyncUI, deviceName, platformName, sourceLabels, unidentified, uploadSummary } from "./sync.js";
import { createSettingsUI } from "./settings.js";
import { createMemberUI } from "./members.js";
import { createTaskUI } from "./tasks.js";

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const $ = (selector) => document.querySelector(selector);
const view = $("#view"),
  dialog = $("dialog"),
  refresh = $("#refresh");
const labels = {
  messages: "手动记录",
  wechat: "微信",
  qq: "QQ",
  chat: "其他聊天",
  notifications: "普通通知",
  browser: "浏览记录",
};
const paths = {
  member: "M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1",
  home: "M3 10l9-7 9 7v10a1 1 0 0 1-1 1h-5v-8H9v8H4a1 1 0 0 1-1-1z",
  devices: "M11 17H3V4h16v4M1 20h10M15 10h7v11h-7zM18 18h1",
  sources: "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
  bell: "M18 8a6 6 0 0 0-12 0c0 6-3 7-3 9h18c0-2-3-3-3-9M10 20q2 3 4 0",
  filters:
    "M3 6h4m5 0h9M3 18h9m5 0h4M7 6a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0M12 18a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0",
  settings:
    "M9 3l.6-1h4.8l.8 3L18 6l3-.3 2 4-2.5 2.3v1L23 15l-2 4-3-.4-2.8 1.1-.8 2.3H9.6l-.8-2.3L6 18.6 3 19l-2-4 2.5-2v-1L1 9.7l2-4L6 6l2.8-1zM8.5 12a3.5 3.5 0 1 0 7 0 3.5 3.5 0 0 0-7 0",
  plug: "M9 3v5m6-5v5M5 8h14M7 8v4a5 5 0 0 0 10 0V8M12 17v4",
  refresh: "M20 10a8 8 0 1 0-.5 6M20 4v6h-6",
  add: "M12 4v16M4 12h16",
  close: "M6 6l12 12M18 6 6 18",
  right: "M9 6l6 6-6 6",
  back: "M20 12H4l7-7M4 12l7 7",
  up: "M6 15l6-6 6 6",
  down: "M6 9l6 6 6-6",
  phone:
    "M7 2h10a1.5 1.5 0 0 1 1.5 1.5v17A1.5 1.5 0 0 1 17 22H7a1.5 1.5 0 0 1-1.5-1.5v-17A1.5 1.5 0 0 1 7 2M11 18.5h2",
  laptop: "M3.5 17V5h17v12M2 17h20l-1.5 3h-17z",
  tablet: "M4 2.5h16v19H4zM11 18.5h2",
  qr: "M3 3h6v6H3zM15 3h6v6h-6zM3 15h6v6H3zM15 15h2v2h-2zM21 14v3M14 21h3M21 20v1",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2",
  send: "M4 17v3h16v-3M12 15V3l-5 5M12 3l5 5",
  check: "M4 12l5 5L20 6",
  copy: "M9 9h12v12H9zM15 6V3H3v12h3",
  remove: "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
  cloud: "M6 19h12a4.5 4.5 0 1 0-.7-9A6.5 6.5 0 0 0 5 9a5 5 0 0 0 1 10",
  web: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M3 12h18M12 3q-8 9 0 18 8-9 0-18",
  chat: "M4 4h16v13H9l-5 4zM8 9h8m-8 4h5",
  webhook: "M9 8l3-3a5 5 0 1 1 7 7l-3 3m-1 1-3 3a5 5 0 1 1-7-7l3-3M8 16l8-8",
  mail: "M3 5h18v14H3zM3 5l9 8 9-8",
  calendar: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M8 3v4m8-4v4M3 10h18M8 14h2m4 0h2m-8 3h2",
};
function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children.filter((x) => x != null));
  return node;
}
function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"),
    p = document.createElementNS(ns, "path");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  p.setAttribute("d", paths[name]);
  svg.append(p);
  return svg;
}
function button(text, glyph, fn, cls = "") {
  const node = el("button", cls, glyph && icon(glyph), text && el("span", "", text));
  node.type = "button";
  node.addEventListener("click", fn);
  return node;
}
function control(title, glyph, fn) {
  const node = button(null, glyph, fn, "icon-button");
  node.title = title;
  node.setAttribute("aria-label", title);
  return node;
}
function input(value = "", placeholder = "") {
  return Object.assign(el("input"), { value, placeholder, autocomplete: "off", spellcheck: false });
}
function select(values, value, name, onChange) {
  const field = el("select");
  for (const [id, text] of Object.entries(values)) field.add(new Option(text, id));
  field.value = value;
  field.setAttribute("aria-label", name);
  if (onChange) field.onchange = () => onChange(field.value);
  return field;
}
function toggle(label, checked, onChange) {
  const checkbox = Object.assign(el("input"), { type: "checkbox", checked });
  checkbox.onchange = () => onChange(checkbox.checked);
  return el("label", "switch", label, checkbox);
}
function pairText(title, subtitle) {
  return el("div", "grow pair-text", el("strong", "", title), subtitle && el("small", "", subtitle));
}
const panel = (...rows) => el("div", "panel", ...rows);
const head = (title, ...items) => el("div", "heading", el("h2", "grow", title), ...items);
const badge = (name) => el("div", "badge", icon(name));
function line(name, primary, secondary, ...items) {
  return el("div", "row", name && badge(name), pairText(primary, secondary), ...items);
}
const nav = { home: "概览", devices: "设备", sources: "数据来源", filters: "筛选规则", settings: "设置" };
let state,
  section = "home",
  busy = false,
  resumeGuide,
  toastTimer,
  expiryTimer,
  pairingTimer,
  edit = false;
const warning = $("#notice");
function notify(text) {
  clearTimeout(toastTimer);
  const toast = $("#toast");
  (dialog.open ? dialog : document.body).append(toast);
  toast.textContent = text;
  toast.hidden = false;
  toastTimer = setTimeout(() => (toast.hidden = true), 3000);
}
function clearDialog() {
  clearInterval(expiryTimer);
  clearInterval(pairingTimer);
  const toast = $("#toast");
  toast.hidden = true;
  document.body.append(toast);
  dialog.replaceChildren();
}
function dismiss() {
  dialog.close();
  clearDialog();
  returnToGuide();
}
// The same editors run both from the dashboard and from the first-run guide.
// Wait for any save, reload or follow-up dialog (e.g. a pairing QR) to finish.
function returnToGuide() {
  if (busy || dialog.open || !resumeGuide) return;
  const resume = resumeGuide;
  resumeGuide = null;
  run(() => resume(state));
}
async function guideStep(open, resume) {
  const original = dialog.firstChild;
  await open();
  if (!original.isConnected) resumeGuide = resume;
}
function show(title, content, ...buttons) {
  clearDialog();
  const heading = head(title, control("关闭", "close", dismiss));
  heading.firstChild.id = "dialog-title";
  dialog.append(heading, content, el("div", "error"), el("div", "buttons", ...buttons));
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}
dialog.oncancel = (e) => {
  e.preventDefault();
  if (!busy) dismiss();
};
function confirmAction(title, prompt, action, fn, danger = false) {
  show(
    title,
    el("p", "", prompt),
    button("取消", null, dismiss, "quiet"),
    button(action, null, fn, danger ? "danger" : "primary"),
  );
}
function fail(text) {
  const box = dialog.open ? dialog.querySelector(".error") : warning;
  box.hidden = false;
  box.textContent = text;
}
async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const node = Object.assign(el("textarea", "copy-helper"), { value: text, readOnly: true });
    (dialog.open ? dialog : document.body).append(node);
    node.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } finally {
      node.remove();
    }
    if (!copied) return fail("复制失败，请检查剪贴板权限。");
  }
  notify("已复制");
}
async function run(task, background = false) {
  if (busy && !background) return;
  if (!background) busy = true;
  if (!background) {
    warning.hidden = true;
    if (dialog.open) dialog.querySelector(".error").textContent = "";
    refresh.classList.add("spin");
    document.body.classList.add("busy");
    view.setAttribute("aria-busy", "true");
  }
  try {
    await task();
  } catch (err) {
    // Do not echo raw HTTP errors or a serialized request containing private data.
    const msg = String(err.message || "");
    const safe = /^[\u3400-\u9fff，。、\sA-Za-z0-9_-]{1,80}$/.test(msg) && /[\u3400-\u9fff]/.test(msg);
    if (!background) fail(safe ? msg : "操作未完成，请刷新后重试。");
  } finally {
    if (!background) {
      busy = false;
      view.setAttribute("aria-busy", "false");
      refresh.classList.remove("spin");
      document.body.classList.remove("busy");
      returnToGuide();
    }
  }
}
const post = (op, fields = {}) => bridge.apiPost("center/action", {
  ...fields, op, nonce: state.nonce, ...(state.member_id && { member_id: state.member_id }),
});
const secondary = () => state?.member_id && state.member_id !== "default";
const readStatus = () => secondary()
  ? post("member_open", { id: state.member_id })
  : bridge.apiGet("center/status");
async function reload() {
  state = await readStatus();
  render();
}
function save(op, fields, done, after) {
  return run(async () => {
    await post(op, fields);
    edit = false;
    dismiss();
    await reload();
    if (done) notify(done);
    if (after) await after(state);
  });
}
function navigate(next) {
  if (next === section || busy) return;
  if (edit) {
    return confirmAction("放弃更改？", "当前页面有未保存的更改。", "放弃", () => {
      edit = false;
      dismiss();
      navigate(next);
    });
  }
  warning.hidden = true;
  $("#toast").hidden = true;
  section = next;
  render();
  window.scrollTo(0, 0);
}
for (const [id, title] of Object.entries(nav)) {
  const node = button(title, id, () => navigate(id), "tab");
  node.dataset.tab = id;
  $("nav").append(node);
}
refresh.append(icon("refresh"));
refresh.onclick = () =>
  !state ? start() : edit
    ? confirmAction("重新加载？", "当前页面有未保存的更改。", "重新加载", () => {
        edit = false;
        dismiss();
        run(reload);
      })
    : run(reload);

function formatTime(sec) {
  if (!sec) return "尚未同步";
  const date = new Date(sec * 1000);
  const short = date.toDateString() === new Date().toDateString();
  return date.toLocaleString("zh-CN", {
    month: short ? undefined : "2-digit",
    day: short ? undefined : "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}
function deviceGlyph(id) {
  const device = state.devices.find((d) => d.id === id);
  const kind = device && connected(device) ? platformName(device) : id;
  if (/^(pc|desktop|windows|mac|linux|laptop)/i.test(kind)) return "laptop";
  if (/^(pad|tablet)/i.test(kind)) return "tablet";
  return /^(phone|android|ios)/i.test(kind) ? "phone" : "devices";
}
function render() {
  for (const node of $("nav").children) {
    node.disabled = !state;
    node.setAttribute(
      "aria-current",
      (["webhook", "mail"].includes(section) ? "settings" : section) === node.dataset.tab ? "page" : "false",
    );
  }
  view.replaceChildren();
  $(".member-bar")?.remove();
  if (!state) return;
  if (state.members?.length > 1) view.before(members.selector(state, manageMembers));
  if (section === "settings") return settings();
  if (section === "webhook" || section === "mail") return preferences.page(section, state);
  if (section === "home") return overview();
  if (!state.listening) {
    const external = state.mode === "external", first = state.mode === "unconfigured";
    view.append(
      head(nav[section]),
      panel(
        external
          ? linkRow("cloud", "由独立接收器管理", "查看接收器连接", () => navigate("settings"))
          : first
            ? linkRow("qr", "先连接第一台设备", "设置接收器并生成配对码", setup)
            : linkRow("refresh", "重新启动接收器", state.problem, () => save("retry", {}, "已重试启动")),
      ),
    );
    return;
  }
  if (section === "devices") return devices();
  if (section === "sources") return syncUI.sources(state);
  if (section === "filters") {
    if (state.devices.some(connected)) return syncUI.filters(state);
    view.append(head("筛选规则"), panel(linkRow("qr", "连接第一台设备", null, () => navigate("devices"))));
  }
}
function overview() {
  const art = Object.assign(el("img", "art"), { src: "./transfer.svg", alt: "" });
  const ready = state.listening,
    remote = state.mode === "external",
    first = state.mode === "unconfigured";
  const devices = (state.devices || []).filter(connected);
  const last = Math.max(0, ...devices.map((d) => d.last_sync || 0));
  const pending = devices.reduce((n, d) => n + d.pending, 0);
  const title = ready
    ? devices.length
      ? "设备同步"
      : "连接第一台设备"
    : remote
      ? "独立接收器"
      : first
        ? "开始同步"
        : "接收器未启动";
  const status = ready ? "AstrBot 运行中" : remote ? "独立部署" : first ? "尚未设置" : "连接中断";
  const act = ready
    ? devices.length
      ? addButton()
      : pairButton(state.primary, "primary")
    : remote
      ? button("查看设置", "settings", () => navigate("settings"), "secondary")
      : first
        ? button("设置接收器", "add", setup, "primary")
        : button("重新启动", "refresh", () => save("retry", {}, "已重试启动"), "primary");
  const meta =
    ready && last
      ? el(
          "div",
          "summary",
          el("span", "", icon("clock"), "最近同步 " + formatTime(last)),
          el("span", "", icon("send"), "待投递 " + pending + " 条"),
        )
      : null;
  view.append(
    el(
      "section",
      "hero",
      el(
        "div",
        "hero-copy",
        el("div", "status" + (ready ? " active" : ""), status),
        el("h1", "", title),
        meta,
        act,
      ),
      art,
    ),
  );
  if (!ready) {
    if (state.problem) view.append(el("p", "error", state.problem));
    if (remote)
      view.append(panel(line("cloud", "设备与配对由独立接收器管理", "如需更换接收器，请先备份现有数据。")));
    if (section === "home")
      view.append(
        head("常用设置"),
        panel(
          linkRow("chat", "私聊与提醒", state.chat.bound ? "已绑定" : "未绑定", chatSettings),
          linkRow("settings", "服务设置", null, () => navigate("settings")),
        ),
      );
    return;
  }
  const deviceCount = devices.length ? devices.length + " 台已配对" : "尚未配对";
  view.append(
    head("同步管理"),
    panel(
      linkRow("devices", "管理设备", deviceCount, () => navigate("devices")),
      linkRow("sources", "选择同步内容", null, () => navigate("sources")),
      linkRow("filters", "设置上传时机", devices.length === 1
        ? uploadSummary(state.filters_by_device?.[devices[0].id] || state.filters) : null, () => navigate("filters")),
    ),
  );
}
function setup() {
  const url = input(location.protocol === "https:" ? location.origin : "", "https://sync.example.com");
  url.type = "url";
  const start = () => {
    if (!url.value.trim()) return fail("请填写接收器地址。");
    save("setup", { url: url.value.trim() }, null, () => issue(state.primary));
  };
  url.onkeydown = (e) => {
    if (e.key === "Enter") start();
  };
  show(
    "设置接收器",
    el(
      "div",
      "stack",
      el("label", "field", "设备访问地址", url),
      state.unix_socket
        ? null
        : el("p", "muted", "请将此域名的 HTTPS 请求转发到内置接收器端口 " + state.port + "。"),
    ),
    button("启用并配对", "qr", start, "primary"),
  );
  url.select();
}
function editAddress() {
  const url = input(state.url);
  url.type = "url";
  const previous = state.url;
  const apply = () => {
    const updated = url.value.trim();
    if (!updated.startsWith("https://")) return fail("请填写 HTTPS 地址。");
    if (updated === previous) return dismiss();
    confirmAction(
      "更改设备访问地址？",
      "请先备份未同步记录。更改后旧配对码失效，设备需要重新配对，私聊需要重新绑定。",
      "更改地址",
      () => save("address", { url: updated, previous }, "接收器地址已更新"),
    );
  };
  show("内置接收器", el("label", "field", "设备访问地址", url), button("保存", "check", apply, "primary"));
}
function removeDevice(id) {
  const primary = id === state.primary;
  confirmAction(
    primary ? "解除设备配对？" : "移除设备？",
    "设备 " + id + " 的密钥、配对码和权限将失效，未投递给它的消息会取消。已同步的记录会保留。再次连接需要使用新 ID 重新扫码。",
    primary ? "解除配对" : "移除",
    () => save(primary ? "unpair" : "remove", { device: id }, "设备已移除"),
    true,
  );
}
function deviceRow(device) {
  const { id, last_sync: last, pending } = device;
  const info = el(
    "div", "grow pair-text",
    el("div", "name", el("strong", "", deviceName(device))),
    el("small", "activity", last ? "最近同步 " + formatTime(last) : connected(device) ? "等待首次同步" : "尚未配对",
      pending ? "，待投递 " + pending + " 条" : ""),
  );
  const row = el("button", "row device link-row", badge(deviceGlyph(id)), info, icon("right"));
  row.title = id;
  row.setAttribute("aria-label", "管理 " + deviceName(device));
  row.onclick = () => deviceSettings(device);
  if (unidentified(device)) {
    const remove = button("删除", "remove", () => removeDevice(id), "text-link remove");
    remove.setAttribute("aria-label", "删除 " + id);
    return el("div", "device-actions", row, remove);
  }
  if (connected(device)) return row;
  return el("div", "waiting-device", row, pairButton(id, "secondary compact"));
}
const addButton = () => button("添加设备", "add", addDevice, "primary");
const pairButton = (id, cls, text = "扫码配对") => button(text, "qr", () => run(() => issue(id)), cls);
function devices() {
  const active = state.devices.filter(connected);
  const waiting = state.devices.filter((d) => !connected(d) && d.id !== state.primary);
  const reserved = state.devices.find((d) => d.id === state.primary && !connected(d));
  view.append(head("设备", reserved ? pairButton(reserved.id, "primary") : addButton()),
    panel(line("cloud", "AstrBot", "服务器"), ...active.map(deviceRow)));
  if (waiting.length)
    view.append(el("details", "manual-mcp", el("summary", "", "待配对（" + waiting.length + "）"),
      panel(...waiting.map(deviceRow))));
}
function nickname(value = "", placeholder = "选填") {
  const field = input(value, placeholder);
  field.maxLength = 24;
  return el("label", "field", "设备备注", field);
}
function chooseReceivers(selected) {
  return el(
    "div",
    "stack",
    ...Object.entries(labels).filter(([id]) => !Object.hasOwn(sourceLabels, id)).map(([id, label]) =>
      toggle(id === "messages" ? "设备消息和手动记录" : label, selected.has(id), (on) => (on ? selected.add(id) : selected.delete(id))),
    ),
  );
}
function addDevice() {
  const types = { device: "自动识别", phone: "手机", laptop: "笔记本电脑", desktop: "台式电脑", tablet: "平板电脑" };
  const name = input("", "例如 laptop");
  const suffix = randomId().slice(0, 8);
  let suggested = "device_" + suffix;
  const type = select(types, "device", "设备类型", (kind) => {
    const useSuggestion = !name.value.trim() || name.value === suggested;
    suggested = kind + "_" + suffix;
    if (useSuggestion) name.value = suggested;
  });
  name.value = suggested;
  name.maxLength = 64;
  const receive = new Set(["messages"]);
  const note = nickname();
  let mail_allowed = false;
  const add = () => {
    const device = name.value.trim();
    if (!/^[a-zA-Z0-9_-]{1,64}$/.test(device)) return fail("设备 ID 只能包含字母、数字、下划线和短横线。");
    save("add", { device, receive: [...receive], mail_allowed, label: note.querySelector("input").value.trim() }, null, () => issue(device));
  };
  show(
    "添加设备",
    el(
      "div",
      "stack",
      el("label", "field", "设备类型", type),
      note,
      el("details", "manual-mcp", el("summary", "", "设备 ID"), name),
      el("h3", "", "接收权限"),
      chooseReceivers(receive),
      el("h3", "", "邮箱权限"),
      toggle("查看和添加邮箱", mail_allowed, (on) => (mail_allowed = on)),
    ),
    button("添加并配对", "qr", add, "primary"),
  );
  name.setAttribute("aria-label", "设备 ID");
}
function deviceSettings(device, permissionsOnly = false) {
  const id = device.id,
    primary = id === state.primary;
  const receive = new Set(device.receive);
  let mail_allowed = device.mail_allowed === true;
  const note = nickname(device.label, platformName(device) || "选填");
  const body = el(
    "div", "stack",
    unidentified(device) ? el("small", "", device.last_sync
      ? "尚未识别设备平台。上次同步于 " + formatTime(device.last_sync) + "。"
      : "等待首次同步，尚未识别设备平台。") : null,
    !permissionsOnly && device.model ? line(deviceGlyph(id), "硬件型号", device.model) : null,
    permissionsOnly ? el("small", "", "设备 ID  " + id) : el("div", "field-title",
      el("details", "device-id grow", el("summary", "", "设备 ID"), el("small", "", id)),
      pairButton(id, "secondary compact", connected(device) ? "重新配对" : "扫码配对")),
    permissionsOnly ? null : note,
    el("h3", "", "接收权限"),
    chooseReceivers(receive),
    el("h3", "", "邮箱权限"),
    toggle("查看和添加邮箱", mail_allowed, (on) => (mail_allowed = on)),
  );
  const apply = () => save("receive", {
    previous: { receive: device.receive, mail_allowed: device.mail_allowed === true, label: device.label || "" },
    device: id, receive: [...receive], mail_allowed,
    label: permissionsOnly ? device.label || "" : note.querySelector("input").value.trim(),
  }, "设备设置已更新");
  if (!permissionsOnly && (!primary || connected(device)))
    body.append(button(primary ? "解除配对" : "移除设备", "remove", () => removeDevice(id), "text-link remove"));
  show(
    deviceName(device),
    body,
    button(
      "保存",
      "check",
      () => device.receive.includes("messages") && !receive.has("messages")
        ? confirmAction("停止接收设备消息？", "发往这台设备、尚未投递的定向消息将被取消。", "停止接收", apply, true)
        : apply(),
      "primary",
    ),
  );
}
async function issue(device) {
  const ticket = await post("pair", { device });
  const picture = Object.assign(el("img", "code"), { alt: "一次性配对二维码", src: ticket.qr });
  const time = el("time");
  const copyLink = button("复制配对链接", "copy", () => copy(ticket.link), "secondary");
  const again = button("重新生成", "refresh", () => run(() => issue(device)), "quiet");
  const peer = state.devices.find((d) => d.id === device) || { id: device };
  const body = el("div", "qr-body", el("strong", "", connected(peer) || peer.label ? deviceName(peer) : "连接到 AstrBot"),
    el("small", "", "设备 ID  " + device), el("small", "", state.url), picture, time);
  show("扫码配对", body, again, copyLink);
  const tick = () => {
    const left = Math.ceil(ticket.expires - Date.now() / 1000);
    if (left <= 0) {
      clearInterval(expiryTimer);
      clearInterval(pairingTimer);
      picture.remove();
      copyLink.remove();
      time.textContent = "配对码已过期";
    } else time.textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") + " 后过期";
  };
  // A first sync is proof of a working connection. Existing devices can also
  // sync independently of the QR, so never infer a re-pair from their heartbeat.
  if (!state.devices.find((d) => d.id === device)?.last_sync) {
    let checking = false;
    pairingTimer = setInterval(async () => {
      if (checking || busy || document.hidden) return;
      checking = true;
      try {
        const next = await readStatus();
        if (!busy && picture.isConnected && next.devices?.find((d) => d.id === device)?.last_sync) {
          state = next;
          dismiss();
          render();
          notify(deviceName(next.devices.find((d) => d.id === device)) + " 已同步");
        }
      } catch {
        // Brief outages should not remove a still valid pairing code.
      } finally {
        checking = false;
      }
    }, 4000);
  }
  expiryTimer = setInterval(tick, 1000);
  tick();
}

function linkRow(name, title, secondary, activate) {
  const row = el("button", "row link-row", badge(name), pairText(title, secondary), icon("right"));
  row.type = "button";
  row.onclick = activate;
  return row;
}
function chatSettings() {
  preferences.dialog("chat", "私聊与提醒", state);
}
function proactiveSettings() {
  preferences.dialog("proactive", "AI 主动提醒", state);
}
function calendarRow() {
  return linkRow("calendar", "Google 日历", state.proactive?.calendar_connected ? "已连接" : "未连接",
    () => preferences.calendar(state));
}
function randomId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (n) => n.toString(16).padStart(2, "0")).join("");
}
function dshPatch(url, manualAuth) {
  // A profile patch is a list of operations. A bare plugin row only overrides an existing id.
  const auth = manualAuth || "Bearer ${credential:PSYNC_TOKEN}";
  return [
    "- insert:",
    "    - id: mcp-psync",
    "      name: '@deepseek-ai/dsh-mcp-client'",
    ...(manualAuth ? [] : ["      inject: [credentials]"]),
    "      config:",
    "        serverName: psync",
    "        transport: streamable-http",
    "        url: " + JSON.stringify(url),
    "        startupTimeoutMs: 10000",
    ...(manualAuth ? [] : ["        expandTemplates: true"]),
    "        headers:",
    "          Authorization: " + JSON.stringify(auth),
    // The manual preset keeps its original on-demand behavior.
    ...(manualAuth ? [] : ["          X-PSync-Client: " + JSON.stringify(randomId())]),
  ].join("\n");
}
function dshWebPrompt() {
  // Use the saved grant, never the unsaved checkboxes or the one-time token.
  const grant = state.mcp;
  const read = readableSources().some((id) => grant.sources.includes(id));
  if (!grant.enabled || (!read && !grant.write)) throw Error("请先授权读取或保存手动记录。");
  if (!/^https:\/\/(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?\/?$/.test(state.url))
    throw Error("请检查接收器的 HTTPS 地址。");
  const tools = [read && "mcp__psync__sync_updates", grant.write && "mcp__psync__save_note"].filter(Boolean);
  return [
    "为私人 DSH Web 接入 psync。只查 ~/.dsh/profiles/web/cordis.patch.yml，不找管理页、不扫目录、不装依赖。",
    "匹配 serverName: psync。同址只补缺失的标识，保留原 id、X-PSync-Client、凭据及其他配置。没有该连接才按原文追加以下顶层操作。仅当个人配置目录已存在时可新建文件。",
    "路径不符、共享配置、同名异址、重复或缺凭据就停并说明。不要索取或输出密钥、文件内容。",
    "只核对一次工具列表中的 " + tools.join("、") + "。未发现就报告待确认。不读写记录、不重试、不重启。",
    "```yaml",
    dshPatch(state.url.replace(/\/$/, "") + "/mcp"),
    "```",
  ].join("\n");
}
function agentPromptButtons() {
  return el(
    "div",
    "stack",
    button("复制 DSH Web 指令", "copy", () => run(() => copy(dshWebPrompt())), "secondary"),
    button(
      "复制通用指令",
      "copy",
      () => run(async () => copy((await post("mcp_prompt")).prompt.replaceAll("<client-id>", randomId()))),
      "secondary",
    ),
  );
}
function readableSources() {
  return state.context_sources.filter((id) => id !== "browser" || state.browser_enabled);
}
function mcpSettings() {
  const grant = state.mcp;
  const available = readableSources();
  const chosen = new Set(available.filter((id) => grant.sources.includes(id)));
  let write = grant.write;
  const body = el("div", "stack", el("h3", "", "允许读取"));
  if (!available.length) {
    body.append(
      el("p", "muted", "先到「数据来源」选择允许检索的内容。"),
      button(
        "选择数据来源",
        "sources",
        () => {
          dismiss();
          navigate("sources");
        },
        "secondary",
      ),
    );
  }
  for (const id of available)
    body.append(
      toggle(labels[id], chosen.has(id), (checked) => (checked ? chosen.add(id) : chosen.delete(id))),
    );
  body.append(
    el("h3", "", "允许写入"),
    toggle("保存手动记录", write, (checked) => (write = checked)),
  );
  if (grant.enabled) {
    body.append(
      agentPromptButtons(),
      button(
        "撤销连接",
        "remove",
        () =>
          confirmAction(
            "撤销 MCP 连接？",
            "当前令牌将立即失效。",
            "撤销",
            () => save("mcp_revoke", {}, "已撤销连接"),
            true,
          ),
        "text-link remove",
      ),
    );
  }
  const issueConfig = () =>
    run(async () => {
      const { url, token } = await post("mcp_create", { sources: [...chosen], write });
      // The token is disclosed once. Keep it out of state, URLs, storage and the DOM.
      state.mcp = { enabled: true, sources: [...chosen], write };
      render();
      mcpCredentials(url, token);
    });
  const apply = () => {
    if (!chosen.size && !write) return fail("请选择至少一项权限。");
    if (grant.enabled)
      confirmAction("重新生成配置？", "原令牌将失效，已连接的客户端需要更新配置。", "重新生成", issueConfig);
    else issueConfig();
  };
  show("MCP 连接", body, button(grant.enabled ? "重新生成配置" : "生成连接配置", "plug", apply, "primary"));
}
function mcpCredentials(url, token) {
  const auth = "Bearer " + token;
  const manual = el(
    "div",
    "stack",
    button("复制 Authorization 值", "copy", () => copy(auth), "secondary"),
    button("复制 DSH 配置", "copy", () => copy(dshPatch(url, auth)), "secondary"),
    button(
      "复制 MCP JSON",
      "copy",
      () =>
        copy(
          JSON.stringify(
            {
              mcpServers: {
                psync: {
                  type: "http",
                  url,
                  headers: { Authorization: auth },
                },
              },
            },
            null,
            2,
          ),
        ),
      "secondary",
    ),
    button("复制本地代理配置", "copy", () => copy(JSON.stringify({ url, token })), "secondary"),
  );
  const content = el(
    "div",
    "stack",
    el(
      "div",
      "field-title",
      el("small", "grow", url),
      control("复制地址", "copy", () => copy(url)),
    ),
    el(
      "div",
      "field-title",
      pairText("PSYNC_TOKEN", "本机凭据，仅本次可复制"),
      button("复制令牌", "copy", () => copy(token), "text-link"),
    ),
    agentPromptButtons(),
    el("details", "manual-mcp", el("summary", "", "手动配置"), manual),
    el("small", "muted", "请勿将令牌或手动配置发送到对话。"),
  );
  show("连接 Agent", content, button("完成", "check", dismiss, "primary"));
}
const shared = {
  el,
  input,
  select,
  toggle,
  button,
  control,
  head,
  panel,
  linkRow,
  show,
  confirmAction,
  save,
  post,
  run,
  fail,
  navigate,
  view,
  reload,
  dismiss,
  copy,
  notify,
  setup,
  guideStep,
  receiving: (device) => deviceSettings(device, true),
  sourceOptions: (current) => syncUI.sourceOptions(current),
  labels,
  pairText,
  proactiveSettings,
  example: webhookExample,
  randomId,
};
const members = createMemberUI({ ...shared, icon, line }, (op, fields) =>
  run(async () => {
    const next = await post(op, fields);
    resumeGuide = null;
    dismiss();
    edit = false;
    section = "home";
    state = next;
    render();
    window.scrollTo(0, 0);
    if (op !== "member_rename" && state.proactive?.needs_setup) await preferences.welcome(state);
  }),
);
function manageMembers() {
  if (busy) return;
  if (!edit) return members.open(state);
  confirmAction("放弃更改？", "当前页面有未保存的更改。", "放弃", () => {
    edit = false;
    render();
    members.open(state);
  });
}
const preferences = createSettingsUI(shared);
const taskSettings = createTaskUI(shared);
const syncUI = createSyncUI({
  ...shared, line, icon, addDevice, deviceGlyph, pairButton, calendarRow,
  mark: (dirty) => { edit = dirty; },
});
function settings() {
  const external = state.mode === "external";
  const address = state.listening
    ? linkRow("web", "设备访问地址", state.url, editAddress)
    : state.mode === "unconfigured"
      ? linkRow("web", "设置接收器", null, setup)
      : null;
  view.append(
    head("同步与提醒"),
    panel(
      state.members && !secondary() ? linkRow("member", "成员管理", state.members.length + " 位成员", manageMembers) : null,
      secondary() ? null : address,
      secondary() ? null : linkRow("cloud", "接收器连接", external ? "独立接收器" : "内置接收器", () =>
        preferences.dialog("receiver", "接收器连接", state),
      ),
      linkRow("chat", "私聊与提醒", state.chat.bound ? "已绑定" : "未绑定", chatSettings),
      linkRow("bell", "AI 主动提醒", state.proactive?.status || "未启用", proactiveSettings),
      linkRow("clock", "定时任务", null, taskSettings),
      state.listening
        ? linkRow("plug", "MCP 连接", state.mcp?.enabled ? "已启用" : "未启用", mcpSettings)
        : null,
    ),
    head("接入服务"),
    panel(
      calendarRow(),
      linkRow("mail", "邮箱", state.mail_count ? state.mail_count + " 个账户" : "未添加", () =>
        navigate("mail"),
      ),
      secondary() ? null : linkRow("webhook", "Webhook 入口", null, () => navigate("webhook")),
    ),
  );
}
function webhookExample(id) {
  run(async () => {
    const data = await bridge.apiGet("endpoints");
    const endpoint = data.endpoints.find((item) => item.source_id === id);
    if (!endpoint?.configured) return fail("请检查访问地址、密钥和推送目标。");
    webhookDetail(endpoint);
  });
}
function webhookDetail(endpoint) {
  const body = el("div", "stack");
  const textBox = (label, value, multiline = false) => {
    const field = multiline ? el("textarea") : input();
    field.value = value;
    field.readOnly = true;
    field.setAttribute("aria-label", label);
    body.append(
      el(
        "div",
        "field",
        el(
          "div",
          "field-title",
          label,
          button("复制", "copy", () => copy(value), "text-link"),
        ),
        field,
      ),
    );
  };
  for (const recipient of endpoint.target_umos || []) body.append(el("small", "", recipient));
  textBox("Webhook URL", endpoint.url);
  const reveal = button(
    "查看请求头",
    "webhook",
    () => {
      reveal.remove();
      textBox("JSON 请求头", JSON.stringify(endpoint.headers, null, 2), true);
      textBox("逐行请求头", endpoint.header_lines, true);
    },
    "secondary",
  );
  textBox("JSON 消息体", endpoint.body_template, true);
  textBox("纯文本消息体", endpoint.plain_body_template, true);
  body.append(reveal);
  show(endpoint.source_id, body);
}
const start = () =>
  run(async () => {
    if (!bridge) throw new Error("请从 AstrBot 的扩展功能打开主动推送中心。");
    await bridge.ready();
    await reload();
    if (state.proactive?.needs_setup) await preferences.welcome(state);
  });
start();
setInterval(() => {
  if (!busy && state?.listening && !document.hidden && !dialog.open && section === "home" && warning.hidden)
    run(async () => {
      const original = state;
      const next = await readStatus();
      if (
        !busy &&
        original === state &&
        JSON.stringify(next) !== JSON.stringify(state) &&
        !dialog.open &&
        section === "home"
      ) {
        state = next;
        render();
      }
    }, true);
}, 30000);
