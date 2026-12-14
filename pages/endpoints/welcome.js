import { connected, deviceName } from "./sync.js";

export const calendarAccess = { read: "只读主日历", manage: "读写全部日历的日程" };
export const historyLabel = "参考 AstrBot 当前私聊";
export const historyScope = "开启后，提醒模型会收到已绑定私聊中你和助手的近期对话，用于已开启的下一步建议和兴趣分享。";
export const searchScope = "搜索服务只收到预设或自填的公开话题。";
export const confirmationScope = "开启后，已授权的设备消息（单发或广播）和远程筛选操作无需 /同步确认，包括清空规则和另行授权的丢弃规则。不会授予新权限。";
export const interestScope = "有新对话时，模型约每 6 小时整理一次兴趣，聊得多会提前。只记近 30 天的公开话题和偏好，不另存聊天原文。";

export function canSuggest(v) {
  return v.proactive_chat_history || v.proactive_mail || v.proactive_device || v.proactive_predict_sources.length > 0;
}

// A single source of defaults for first use and the empty master switch.
// Never authorize history, habit analysis, tasks, a new account or a chat.
export function recommended(v, info) {
  const next = { ...v, proactive_enabled: true };
  if (info.calendar_connected) next.proactive_calendar = next.proactive_calendar_model = true;
  if (info.mail_ready) next.proactive_mail = true;
  if (info.device_ready) next.proactive_device = true;
  if (canSuggest(next)) next.proactive_predict = true;
  if (info.search_ready || !(next.proactive_calendar || next.proactive_mail ||
      next.proactive_device || next.proactive_predict)) next.proactive_discover = true;
  if (next.proactive_discover && !next.proactive_topics.length && !next.proactive_chat_history)
    next.proactive_discover_chat = true;
  if (next.proactive_discover || next.proactive_predict) next.proactive_followup = true;
  return next;
}

export function hasSources(v) {
  return v.proactive_calendar || v.proactive_mail || v.proactive_device ||
    v.proactive_predict || v.proactive_discover;
}

export function reminderSummary(v) {
  const items = [];
  if (v.proactive_calendar) items.push(v.proactive_calendar_model ? "AI 日程筛选" : "日历提醒");
  if (v.proactive_mail) items.push("新邮件");
  if (v.proactive_device) items.push("设备加急提醒");
  if (v.proactive_predict) items.push("下一步建议");
  if (v.proactive_discover) items.push("兴趣分享");
  if (v.proactive_chat_history && (v.proactive_discover || v.proactive_predict)) items.push(historyLabel);
  if (v.proactive_followup && (v.proactive_discover || v.proactive_predict)) items.push("私聊接续");
  return items.join("、");
}

export function scope(v, info) {
  const inputs = [];
  if (v.proactive_calendar_model && v.proactive_calendar)
    inputs.push(v.proactive_calendar_digest ? "临近和简报日程的标题和时间" : "临近日程的标题和时间");
  if (v.proactive_mail) inputs.push("邮件主题和发件人");
  if (v.proactive_device) inputs.push("加急提醒摘要");
  if (v.proactive_predict && v.proactive_predict_sources.length) inputs.push("已选近期记录");
  if (v.proactive_discover) inputs.push("公开话题和搜索摘要");
  const notes = [];
  if (inputs.length) notes.push("提醒模型可收到" + inputs.join("、") + "，并参考私聊人格和偏好。");
  if (v.proactive_discover) {
    if (v.proactive_chat_history) notes.push(interestScope);
    const local = v.proactive_discover_chat ? "在本地从新私聊匹配兴趣。" : "";
    notes.push(local + searchScope + (info.search_ready ? "" : "需要在 AstrBot 配置网页搜索。"));
  }
  return notes.join("");
}

// Use the normal, individually confirmed editors. Never bundle a permission
// change into the recommendation save, or reuse a revision after an account edit.
function permissions(ui, state, editors, resume) {
  const { el, linkRow, panel, guideStep, labels } = ui;
  const { dialog, calendar } = editors;
  const step = (icon, name, detail, open) => linkRow(icon, name, detail, () => guideStep(open, resume));
  const account = (icon, name, detail, group, section) =>
    step(icon, name, detail, () => dialog(group, name, state, section));
  const skip = ui.toggle(ui.pairText("免二次确认", confirmationScope), state.chat.sync_skip_confirmation === true,
    async (on) => {
      mode.disabled = true;
      await ui.run(async () => {
        const group = "chat";
        const { revision } = await ui.post("settings_get", { group });
        await ui.post("settings_save", { group, revision, values: { sync_skip_confirmation: on } });
        state.chat.sync_skip_confirmation = on;
        ui.notify(on ? "已开启免二次确认" : "已关闭免二次确认");
      });
      mode.checked = state.chat.sync_skip_confirmation === true;
      mode.disabled = false;
    });
  const mode = skip.querySelector("input");
  mode.setAttribute("aria-label", "免二次确认");
  const content = el("div", "stack",
    el("small", "", "各项权限单独保存。暂不开启主动提醒也会保留已保存的权限。"),
    panel(
      skip,
      account("chat", "私聊与提醒", "绑定本人私聊，设置设备消息、远程筛选和加急提醒", "chat"),
      step("calendar", "Google 日历", state.proactive.calendar_connected
        ? (state.proactive.calendar_manage ? calendarAccess.manage : calendarAccess.read)
        : "连接 Google 账号并选择授权范围",
        () => calendar(state, true)),
      account("mail", "添加邮箱", state.mail_count ? "已有 " + state.mail_count + " 个账户" : "接收新邮件",
        "mail", "mail_accounts"),
      state.mail_count ? account("send", "邮件通知", state.proactive.mail_ready ? "已发往本人私聊" : "选择通知会话",
        "mail", "delivery") : null,
      state.mail_count ? account("sources", "邮件检索", "选择允许查询的邮箱", "mail", "lookup") : null,
    ),
  );
  if (state.listening) {
    const { route, history, notificationHelp, key } = ui.sourceOptions(state);
    content.append(panel(
      step("bell", "手机通知", state.notification_policy.paused ? "已暂停" : "选择收发设备", () => route()),
      step("web", "浏览记录", state.browser_enabled ? "已开启" : "未开启", () => route(true)),
      step("sources", "允许检索的内容",
        state.context_sources.length ? "已授权 " + state.context_sources.length + " 类" : "未授权", history),
    ), ui.button("手机授权步骤", "phone", () => guideStep(notificationHelp, resume), "text-link"));
    if (state.browser_enabled) content.append(key);
    const devices = state.devices.filter((d) => d.id !== state.primary || connected(d)).map((device) => {
      const granted = ["messages", "browser"].filter((id) => device.receive.includes(id))
        .map((id) => id === "messages" ? "设备消息和手动记录" : labels[id]);
      if (device.mail_allowed) granted.push("查看和添加邮箱");
      const name = deviceName(device);
      const unique = state.devices.some((other) => other !== device && deviceName(other) === name)
        ? name + "（" + device.id + "）" : name;
      const row = step("devices", unique, granted.join("、") || "未授权", () => ui.receiving(device));
      row.setAttribute("aria-label", "接收权限 " + unique);
      return row;
    });
    if (devices.length) content.append(el("h3", "", "各设备的接收权限"), panel(...devices));
  } else if (state.mode === "unconfigured") {
    content.append(panel(step("cloud", "设置接收器", "启用后可设置手机通知、浏览记录和各设备的接收权限", ui.setup)));
  } else {
    content.append(el("small", "", state.mode === "external"
      ? "请在独立接收器管理设备权限和数据来源。" : "接收器恢复运行后可设置设备权限。"));
  }
  return el("details", "manual-mcp", el("summary", "", "接收权限"), content);
}

export async function welcome(ui, state, editors, selections = new Map(), previous = null) {
  const { owner } = editors;
  const { el, post, show, button, toggle, pairText, save, dismiss, fail, copy } = ui;
  const note = (text) => el("small", "", text);
  const stack = (...nodes) => el("div", "stack", ...nodes);
  const group = "proactive";
  const { values, revision } = await post("settings_get", { group });
  if (!state.proactive?.needs_setup || values.proactive_enabled || hasSources(values)) return;
  const info = state.proactive;
  const draft = recommended(values, info);
  const offerSharing = draft.proactive_discover;
  const rows = el("div", "panel welcome-options");
  const disclosure = note("");
  const apply = button("使用推荐设置", "check", () =>
    save("settings_save", { group, revision, values: draft }, null, finish), "primary");
  const skip = button("暂不开启", null, () =>
    save("settings_save", { group, revision, values }, "已跳过，可在设置中开启"), "quiet");

  function choice(name, label, details, change, optional = false) {
    const key = "proactive_" + name;
    if (!draft[key] && !optional) return null;
    if (selections.has(key)) {
      draft[key] = selections.get(key);
      change?.(draft[key]);
    }
    const row = toggle(pairText(label, details), draft[key], (on) => {
      selections.set(key, on);
      draft[key] = on;
      change?.(on);
      refresh();
    });
    row.querySelector("input").setAttribute("aria-label", label);
    rows.append(row);
    return row;
  }

  choice("calendar", "日历提醒", "默认提前 15 分钟，由 AI 筛选值得提醒的日程。",
    (on) => { draft.proactive_calendar_model = on; });
  choice("mail", "新邮件", "由 AI 整理发往本人私聊的新邮件。");
  choice("device", "设备加急提醒", "合并同一件事的加急消息。");
  choice("chat_history", historyLabel, historyScope, null, true);
  const predict = choice("predict", "下一步建议", "有足够线索时，给你一句具体的准备建议。", null, true);
  const share = choice("discover", "兴趣分享", "每天 08:00 至 22:00 随机抽一次，找到有趣的内容才分享。", null, true);
  const followup = choice("followup", "私聊接续", "15 分钟内的下一条私聊可接着聊建议或分享，该轮暂停工具。", null, true);

  function dependent(row, key, available) {
    if (!row) return;
    row.hidden = !available;
    draft[key] = available && row.querySelector("input").checked;
  }
  function refresh() {
    dependent(predict, "proactive_predict", canSuggest(draft));
    dependent(share, "proactive_discover", offerSharing || draft.proactive_chat_history);
    draft.proactive_discover_chat = draft.proactive_discover && !draft.proactive_chat_history && !draft.proactive_topics.length;
    dependent(followup, "proactive_followup", draft.proactive_predict || draft.proactive_discover);
    apply.disabled = !hasSources(draft);
    disclosure.textContent = apply.disabled ? "可以选择一项，或点「暂不开启」。" : scope(draft, info);
  }
  refresh();
  const grants = permissions(ui, state, editors, (current) =>
    welcome(ui, current, editors, selections, reminderSummary(draft)));
  grants.open = previous !== null;
  // When a newly connected service adds a recommendation, show its switch and
  // model disclosure before the user reaches the save button.
  const changed = grants.open && previous !== reminderSummary(draft);
  show("开启主动提醒", stack(
    el("p", "", changed ? "已根据接收权限更新推荐，请核对要开启的功能和模型可见内容。"
      : "已选好推荐功能。只发到你绑定的本人私聊，随时可以调整。"),
    rows, disclosure, grants,
  ), skip, apply);
  if (grants.open && !changed) grants.querySelector("summary").scrollIntoView({ block: "start" });

  async function finish(current, savedChat = false) {
    const done = button("完成", "check", dismiss, "primary");
    const steps = stack(el("strong", "", "已保存" + reminderSummary(draft) + "。"));
    let title = savedChat ? "本人私聊已绑定" : "推荐设置已保存";
    if (!current.chat.bound && !savedChat) {
      title = "完成私聊绑定";
      const { values, choices, revision } = await post("settings_get", { group: "chat" });
      const picker = owner(values, choices || {});
      const bind = button("保存私聊", "check", () => {
        const error = picker.prepare();
        if (error || !values.sync_owner_id || !values.sync_owner_umo)
          return fail(error || "请选择本人的私聊。");
        const request = { group: "chat", revision, values };
        if (picker.canBind()) request.bind_owner = true;
        save("settings_save", request, null, (updated) => finish(updated, true));
      }, "secondary");
      steps.append(picker, bind);
    } else if (!current.chat.bound) {
      title = "完成私聊绑定";
      steps.append(el("p", "", "在选定的本人私聊中发送 /同步绑定 后，插件才能主动发消息。"),
        button("复制绑定命令", "copy", () => copy("/同步绑定"), "secondary"));
    }
    if (draft.proactive_discover && !current.proactive.search_ready)
      steps.append(note("兴趣分享需要在本人私聊的 AstrBot 配置中启用网页搜索，支持 Tavily、博查或 Brave。"));
    steps.append(note("以后在「设置 → AI 主动提醒」中调整开关、时段和次数。"));
    show(title, steps, done);
  }
}
