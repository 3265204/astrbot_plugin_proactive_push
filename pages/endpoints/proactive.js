import {
  calendarAccess, canSuggest, hasSources, historyLabel, historyScope, interestScope, recommended, reminderSummary, scope,
  searchScope,
} from "./welcome.js";

// Calendar and Gmail share a Web client, never a grant or a login ticket.
export function createProactiveUI(ui, { fields, choose, choices, timeZone, mailUI, openCalendarQuery }) {
  const {
    el, button, toggle, pairText, run, post, save, show, dismiss, confirmAction, proactiveSettings,
  } = ui;
  const stack = (...nodes) => el("div", "stack", ...nodes);
  const note = (text) => el("small", "", text);
  const reminders = () => button("设置 AI 主动提醒", "bell", proactiveSettings, "secondary");
  const calendarQuery = (state) => stack(
    note(!state.chat.sync_calendar_query ? "未授权聊天模型访问日历。"
      : state.chat.sync_calendar_write ? "聊天模型可查询并直接增删改日程。" : "聊天模型只能查询日程。"),
    button("设置私聊日历权限", "chat", () => openCalendarQuery(state), "secondary"),
  );
  const calendarScope = (manage) => manage
    ? "服务器可读取日历列表和全部日历的日程，并在有写入权限的日历中新建、修改和删除日程。"
    : "服务器只读取主日历，不会修改日程。";

  function calendar(state, guided = false) {
    return run(async () => {
      const app = await post("calendar_get");
      const { email, configured, redirect_uri } = app;
      const currentAccess = app.manage === true;
      const login = async (manage) => {
        const flow = manage ? await post("calendar_start", { access: "manage" }) : await post("calendar_start");
        mailUI.login("google", flow, {
          title: manage ? "Google 日历读写授权" : "Google 日历只读授权",
          status: "calendar_status",
          failure({ message, reason }, finish) {
            const help = reason === "api_disabled" ? mailUI.portal(
              "日历 API 页面",
              "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
              "打开 Google Calendar API 页面",
            ) : null;
            finish(typeof message === "string" && message.trim() ? message : "Google 日历授权未完成，请重试。", help);
          },
          retry: () => run(() => login(manage)),
          ready(address) {
            const switchAccount = email && email.toLowerCase() !== address.toLowerCase();
            const changeAccess = email && currentAccess !== manage;
            const confirm = () => save("calendar_confirm", { ticket: flow.ticket }, null, guided ? null : (current) =>
              show("Google 日历已连接",
                stack(pairText(address, manage ? calendarAccess.manage : calendarAccess.read),
                  note(switchAccount
                    ? "已关闭私聊日历权限和主动提醒的日程筛选。可为新账号分别开启。"
                    : changeAccess ? "已关闭私聊日历权限，原有主动提醒设置不变。"
                    : "私聊日历权限与主动提醒分别设置。主动提醒只用主日历。"),
                  calendarQuery(current), reminders()),
                button("完成", "check", dismiss, "primary")));
            show(
              switchAccount ? "切换 Google 日历？" : changeAccess ? "更改日历授权？" : "连接 Google 日历？",
              stack(
                el("strong", "", address),
                note(calendarScope(manage)),
                switchAccount ? note("将停止访问 " + email + " 的日历。切换账号会关闭私聊日历权限和主动提醒的日程筛选。")
                  : changeAccess ? note("更改授权会关闭私聊日历权限，原有主动提醒设置不变。") : null,
                note("聊天模型需单独授权。主动提醒只用主日历。"),
              ),
              button("取消", null, dismiss, "quiet"),
              button(switchAccount ? "确认切换" : changeAccess ? "确认更改" : "确认连接", "check", confirm, "primary"),
            );
          },
        });
      };
      const setup = (manage = currentAccess) => {
        const scope = note(calendarScope(manage));
        const access = ui.select(calendarAccess,
          manage ? "manage" : "read", "日历授权范围", (choice) => {
            scope.textContent = calendarScope(choice === "manage");
          });
        mailUI.setup(
          { ...app, id: "google", label: "Google 日历" },
          () => login(access.value === "manage"),
          stack(note("在 Google Cloud 启用 Google Calendar API，为 Web 应用登记下方回调地址。可与 Gmail 共用应用，无需连接邮箱。"),
            el("label", "field", "日历授权范围", access), scope),
        );
      };
      if (!configured && !email && redirect_uri) return setup();
      const authorize = (manage) => configured ? run(() => login(manage)) : setup(manage);
      const body = stack(
        email ? pairText(email, currentAccess ? calendarAccess.manage : calendarAccess.read)
          : note("登录 Google 默认只读主日历。也可单独申请日程读写权限。"),
        email && !guided ? calendarQuery(state) : null,
        email && !guided ? reminders() : null,
      );
      if (redirect_uri) {
        body.append(
          note(currentAccess ? "改为只读后，服务器只会读取主日历。" : "读写授权可读取日历列表、查询全部日历，并增删改有写入权限的日程。"),
          button(currentAccess ? "改为只读主日历" : "授权日程读写", "calendar", () => authorize(!currentAccess), "secondary"),
        );
        const settings = stack(
          note("在 Google Cloud 启用 Google Calendar API，给现有 Web 应用添加下方地址。若已接入 Gmail，请保留原回调地址。"),
          mailUI.callback(redirect_uri),
          button("Google 应用设置", "settings", () => setup(), "text-link"),
        );
        body.append(email
          ? el("details", "manual-mcp", el("summary", "", "应用与回调地址"), settings)
          : settings);
      } else {
        body.append(mailUI.callback(redirect_uri));
        if (state.mode === "unconfigured")
          body.append(button("设置接收器", "cloud", ui.setup, "secondary"));
      }
      const remove = () => confirmAction("断开 Google 日历？",
        "服务器将停止访问 " + email + " 的日历，保留 Google 日历中的活动。私聊日历权限和主动提醒的日程筛选会同时关闭。",
        "断开连接", () => save("calendar_remove", {}, "已断开日历并关闭查询和筛选权限"), true);
      show("Google 日历", body,
        email ? button("断开连接", "remove", remove, "text-link remove") : null,
        redirect_uri ? button(email ? "重新授权或切换账号" : "登录 Google", "plug",
          () => authorize(currentAccess), "primary") : null,
      );
    });
  }

  function option(v, key, title, description, controls, statusText, changed, extra) {
    const enabled = toggle(el("strong", "", title), v[key] === true, (on) => {
      v[key] = on;
      update();
      changed();
    });
    const status = statusText && v[key] ? el("small", "suggestion-status", statusText) : null;
    const card = el("section", "suggestion-card stack", enabled, status, note(description), extra, controls);
    function update() {
      enabled.querySelector("input").disabled = !v.proactive_enabled;
      controls.hidden = !v[key] || !v.proactive_enabled;
      if (status) status.hidden = controls.hidden;
    }
    update();
    return { card, update };
  }

  function suggestions(v, info, state, changed) {
    // The server already excludes paused and unauthorized sources. A history
    // grant only permits showing a choice here. Never preselect that choice.
    const labels = { ...ui.labels, browser: "浏览标题" };
    const available = Object.keys(labels).filter((key) => info.predict_sources?.includes(key));
    const saved = v.proactive_predict_sources || [];
    const selected = new Set(saved.filter((key) => available.includes(key)));
    const list = el("div", "suggestion-sources");
    const habits = toggle("参考近 7 天的习惯", v.proactive_habits === true,
      (on) => { v.proactive_habits = on; });
    const habitOption = stack(habits, note("在服务器本地分析上方所选记录，仅将重复出现的活动顺序发给模型。"));
    function updateHistory() {
      v.proactive_predict_sources = [...selected];
      habitOption.hidden = !selected.size;
      if (!selected.size) {
        v.proactive_habits = false;
        habits.querySelector("input").checked = false;
      }
    }
    for (const key of available) {
      list.append(toggle(labels[key], selected.has(key), (on) => {
        if (on) selected.add(key);
        else selected.delete(key);
        updateHistory();
      }));
    }
    const stale = saved.filter((key) => !selected.has(key));
    updateHistory();
    const controls = stack(
      note("至少两条线索，近 15 分钟有活动才建议。每小时最多一条。"),
      note("开启「参考 AstrBot 人格整理」后，下一步建议会沿用本人私聊的 AstrBot 人格。提醒模型会收到人格提示和授权的线索。"),
      note("可参考勾选的近 1 小时邮件和设备加急提醒。开启「让模型筛选日程」后，还可参考提前提醒范围内的日程，最长 60 分钟。"),
      available.length ? el("strong", "", "另选近 1 小时的记录") : null,
      available.length ? list : null,
      available.length === Object.keys(labels).length ? null : state.mode === "embedded"
        ? note("在「数据来源 → 允许检索的内容」授权更多来源。浏览和手机通知需开启同步。")
        : note("如需参考设备记录，请先启用内置接收器并授权检索。"),
      habitOption,
    );
    return option(v, "proactive_predict", "下一步建议",
      "例如「你刚查了路线，要去开会吗？先确认下会场入口吧。」",
      controls, info.prediction_status, changed,
      stale.length ? note("「" + stale.map((key) => labels[key] || key).join("、") + "」已不可用，保存时会移除。") : null,
    );
  }

  const isTime = (value) => /^([01]\d|2[0-3]):[0-5]\d$/.test(value);
  function availableMinutes(v) {
    const { proactive_discover_start: start, proactive_discover_end: end } = v;
    if (!isTime(start) || !isTime(end)) return 0;
    const minutes = (value) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3));
    return (minutes(end) - minutes(start) + 1440) % 1440 || 1440;
  }

  function interestSummary(v, info, history) {
    // A draft opt-in only shows the disclosure, never an older profile.
    const authorized = v.proactive_enabled && v.proactive_chat_history && v.proactive_discover;
    const block = stack();
    const clear = () => run(async () => {
      const result = await post("interest_clear", {});
      if (!result?.ok) throw Error("未能清除兴趣摘要，请重试。");
      // Keep the open editor and its unsaved choices, but invalidate the cached summary too.
      info.interest_summary = { items: [], status: "已清除摘要。会从新对话重新了解兴趣，原会话保留。" };
      render();
    });
    function render() {
      block.hidden = !v.proactive_chat_history;
      block.replaceChildren();
      if (block.hidden) return;
      block.append(note(interestScope));
      const summary = authorized && info.interest_summary;
      if (!summary) return;
      const { items = [], updated, status } = summary;
      if (items.length) {
        block.append(el("div", "field-title", el("strong", "", "近期兴趣"),
          button("清除摘要", "remove", clear, "text-link")));
        const angles = { guide: "教程", news: "资讯", ideas: "灵感", review: "评测" };
        for (const [level, label] of [["focus", "重点关注"], ["interest", "感兴趣"], ["avoid", "不想看"]]) {
          const topics = items.filter((item) => item.level === level).map(({ topic, angle }) =>
            level !== "avoid" && angles[angle] ? topic + "（" + angles[angle] + "）" : topic);
          if (topics.length) block.append(el("small", "pair-text", el("strong", "", label), " ", topics.join("、")));
        }
      }
      if (status) block.append(note(status));
      if (updated) block.append(note("更新于 " + updated));
      if (items.length) block.append(note("清除后只从新对话重新了解兴趣，不删除会话。"));
    }
    history.addEventListener("change", render);
    render();
    return block;
  }

  function sharingFrequency(v) {
    const { field, number } = fields(v);
    const count = number("proactive_discover_count", "每天抽取次数");
    count.classList.add("sharing-count");
    const draws = count.querySelector("input");
    Object.assign(draws, { min: 1, step: 1 });
    // The count is the only saved value. Existing custom schedules remain exact.
    const presets = el("div", "sharing-presets");
    presets.setAttribute("role", "group");
    presets.setAttribute("aria-label", "分享频率");
    for (const [name, value] of [["低", 1], ["中", 3], ["高", 6], ["超高", 12]]) {
      const pick = button(name, null, () => {
        draws.valueAsNumber = value;
        draws.dispatchEvent(new Event("input", { bubbles: true }));
      });
      pick.value = value;
      pick.setAttribute("aria-label", name);
      pick.setAttribute("aria-description", "每天随机抽取 " + value + " 次");
      pick.append(el("small", "", value + " 次"));
      presets.append(pick);
    }
    const hours = el("div", "sharing-hours",
      field("proactive_discover_start", "分享开始时间", "", "time"),
      field("proactive_discover_end", "分享结束时间", "", "time"),
    );
    const limit = note("");
    const controls = stack(hours, el("strong", "", "分享频率"), presets, count, limit);
    function updateLimit() {
      const max = availableMinutes(v);
      draws.max = max || 1440;
      for (const pick of presets.children) {
        const value = Number(pick.value);
        pick.setAttribute("aria-pressed", String(draws.valueAsNumber === value));
        pick.disabled = value > max;
      }
      limit.textContent = !max ? "请选择分享开始时间和结束时间。"
        : max < 12 || draws.valueAsNumber > max ? "当前时段每天最多抽取 " + max + " 次。"
        : "也可以直接填写次数。次数越多，搜索和模型用量越大。";
    }
    controls.addEventListener("input", updateLimit);
    updateLimit();
    return controls;
  }

  function discovery(v, info, changed, history) {
    const { field, flag } = fields(v);
    const controls = stack(
      el("small", "suggestion-status", info.search_ready && info.search_status
        ? "私聊搜索使用 " + info.search_status : info.search_status || "尚未配置私聊搜索"),
      interestSummary(v, info, history),
      sharingFrequency(v),
      note("按提醒时区，包含开始时间，不含结束时间。可跨午夜，起止时间相同表示全天。"),
      field("proactive_topics", "公开话题", "独立游戏\n天文摄影", "list"),
      note("每行一个，最多 12 个不同话题，每个 2 至 36 字。请勿填写个人信息或链接。"),
      flag("proactive_discover_chat", "在本地匹配私聊兴趣"),
      note("在本地从今后的本人私聊中匹配话题，结果保留 7 天。此开关不会授权模型读取对话。"),
      note("使用本人私聊启用的 Tavily、博查或 Brave，无需另填密钥。提醒模型会收到话题、搜索摘要、提醒偏好和人格提示。"),
      note("分享内容附原文链接，只发到本人私聊。"),
    );
    return option(v, "proactive_discover", "兴趣分享",
      "每天在所选时段内随机抽取不同的分钟。每次最多分享一条，没有合适的内容就跳过。",
      controls, info.discovery_status === info.search_status ? "" : info.discovery_status, changed);
  }

  const canShare = (v) => v.proactive_chat_history || v.proactive_discover_chat || v.proactive_topics.length > 0;

  function checkDiscovery(v) {
    const topics = v.proactive_topics;
    if (!canShare(v))
      return "请填写公开话题、在本地匹配私聊兴趣，或开启「参考 AstrBot 当前私聊」。";
    if (topics.length > 12) return "最多填写 12 个公开话题。";
    if (new Set(topics.map((topic) => topic.toLowerCase())).size !== topics.length)
      return "请移除重复的公开话题。";
    if (topics.some((topic) => [...topic].length < 2 || [...topic].length > 36))
      return "每个公开话题应有 2 至 36 个字符。";
    if (topics.some((topic) => /@|:\/\/|\bwww\./i.test(topic))) return "请勿在公开话题中填写个人信息或链接。";
    const max = availableMinutes(v);
    if (!max) return "请选择分享开始时间和结束时间。";
    const count = v.proactive_discover_count;
    if (!Number.isInteger(count) || count < 1 || count > max)
      return max === 1 ? "当前时段只有 1 分钟，请填写 1 次。" : "每天抽取次数须为 1 到 " + max + " 之间的整数。";
  }

  function editor(v, state, provider, options) {
    const { field, number, flag } = fields(v);
    const info = state.proactive || {};
    const usedHistory = v.proactive_chat_history;
    const pauseNotice = el("small", "route-summary");
    // Removing access must not require enabling another private source.
    function pausedFeatures(draft) {
      if (!usedHistory || draft.proactive_chat_history) return [];
      const paused = [];
      if (draft.proactive_predict && !canSuggest(draft)) paused.push("proactive_predict");
      if (draft.proactive_discover && !canShare(draft)) paused.push("proactive_discover");
      return paused;
    }
    function updateNotice() {
      const paused = pausedFeatures(v).map((key) => key === "proactive_predict" ? "下一步建议" : "兴趣分享");
      pauseNotice.hidden = !paused.length;
      if (paused.length) pauseNotice.textContent = "未选择其他来源，保存后会暂停" + paused.join("和") + "。";
    }
    const followup = stack(
      flag("proactive_followup", "让私聊接得上建议或分享"),
      note("送达后 15 分钟内，你的下一条普通私聊会临时附上最近一条建议或分享的正文。该轮不调用工具。"),
    );
    const updateFollowup = () => {
      followup.hidden = !v.proactive_enabled || !(v.proactive_predict || v.proactive_discover);
    };
    const next = suggestions(v, info, state, updateFollowup);
    const history = flag("proactive_chat_history", historyLabel);
    const share = discovery(v, info, updateFollowup, history);
    updateFollowup();
    const lead = number("proactive_lead", "提前提醒（分钟）");
    Object.assign(lead.querySelector("input"), { min: 1, max: 180, step: 1 });
    const modelScope = note("");
    const digestScope = note("");
    const calendarExample = note("提醒偏好示例「只提醒我需要准备、赶路或有变更的事，例行占位静默。」");
    function updateCalendar() {
      modelScope.textContent = v.proactive_calendar_model
        ? "模型会收到临近日程的标题、起止时间（开启人格整理时为本人私聊的人格提示），按提醒偏好筛选。不重要的日程可静默。模型不可用时改发普通提醒。"
        : "临近日程由服务器本地直接提醒，不筛选。开启后，模型会收到日程标题、起止时间和本人私聊的人格提示（开启人格整理时）。";
      digestScope.textContent = v.proactive_calendar_model
        ? "列入简报后，今日剩余日程和全天活动的标题、起止时间也会发给模型，按相同偏好筛选。"
        : "将今日剩余日程和全天活动加入简报，日程信息仅在服务器本地整理。";
      calendarExample.hidden = !v.proactive_calendar || !v.proactive_calendar_model;
    }
    const calendarModel = toggle("让模型筛选日程", v.proactive_calendar_model === true, (on) => {
      v.proactive_calendar_model = on;
      updateCalendar();
    });
    calendarModel.querySelector("input").disabled = !info.calendar_connected;
    const calendarOptions = stack(
      lead,
      calendarModel,
      modelScope,
      flag("proactive_calendar_digest", "同时列入今日简报"),
      digestScope,
    );
    calendarOptions.hidden = !v.proactive_calendar;
    updateCalendar();
    const prompt = field("proactive_prompt", "提醒偏好",
      "例如，临时改期立即提醒，常规周报留到简报，推广信息静默。", "textarea");
    prompt.querySelector("textarea").maxLength = 1000;
    const source = (key, name, data, setup) => {
      const hint = setup && el("small", "route-summary", setup);
      if (hint) hint.hidden = !v[key];
      const row = toggle(pairText(name, data), v[key] === true, (on) => {
        v[key] = on;
        if (hint) hint.hidden = !on;
        if (key === "proactive_calendar") {
          calendarOptions.hidden = !on;
          updateCalendar();
        }
      });
      row.querySelector("input").setAttribute("aria-label", name);
      return hint ? stack(row, hint) : row;
    };
    const manual = stack(
      stack(history, note(historyScope + searchScope), pauseNotice),
      next.card,
      share.card,
      followup,
      el("h3", "", "日程提醒"),
      source("proactive_calendar", "Google 日历", "主日历中的非全天日程在设定的提前时间处理一次。",
        !info.calendar_connected && "请在「设置 → Google 日历」连接账号。"),
      calendarOptions,
      el("h3", "", "邮件和设备"),
      note("模型可立即提醒、留到每日简报或静默。模型不可用时保留普通提醒。"),
      source("proactive_mail", "新邮件", "仅限通知发往本人私聊、通过黑白名单的邮件主题和发件人",
        !info.mail_ready && "请添加邮箱，并将邮件通知会话设为已绑定的本人私聊。"),
      source("proactive_device", "设备加急提醒", "已开启的加急提醒摘要",
        !info.device_ready && "请在「私聊与提醒」开启「私聊接收加急提醒」。"),
      note("模型供应商可能收到所选邮件和设备摘要与提醒偏好。AI 统一发送提醒，避免重复。关闭来源清空对应的待整理内容，关闭总开关会全部清空。"),
      el("h3", "", "提醒安排"),
      note("提醒、建议和分享只发到已绑定的本人私聊。"),
      flag("proactive_persona", "参考 AstrBot 人格整理"),
      note("用本人私聊当前人格的人设、称呼和口吻来整理 AI 提醒、每日简报和建议；关闭后使用普通语气。"),
      field("proactive_digest", "每日简报时间", "", "time"),
      timeZone(v, "proactive_timezone", "提醒时区"),
      choose(v, "proactive_provider_id", "提醒模型", choices(options.models), "跟随本人私聊"),
      prompt,
      calendarExample,
    );
    manual.addEventListener("change", updateNotice);
    manual.addEventListener("input", updateNotice);
    updateNotice();
    const details = el("details", "manual-mcp reminder-manual", el("summary", "", "自定义开关与时间"), manual);
    const saved = hasSources(v);
    const target = saved ? { ...v, proactive_enabled: !v.proactive_enabled } : recommended(v, info);
    const summary = stack(
      note((v.proactive_enabled ? "当前已开启" : saved ? "开启后恢复" : "开启后使用推荐设置，包括") +
        reminderSummary(target) + "。"),
      saved ? note("总开关直接保存，保留你的功能选择、时段和次数。") : note(scope(target, info)),
    );
    summary.classList.add("reminder-overview");
    const master = toggle("启用 AI 主动提醒", v.proactive_enabled === true, async (on) => {
      if (!details.open && !details.classList.contains("edited")) {
        const message = !on ? "已关闭，功能选择已保留" : !state.chat.bound ? "已保存，请绑定本人私聊"
          : saved ? "已按上次设置恢复" : "已开启推荐功能";
        await body.submit(target, message);
        if (master.isConnected) master.querySelector("input").checked = v.proactive_enabled;
        return;
      }
      v.proactive_enabled = on;
      details.classList.add("edited");
      next.update();
      share.update();
      updateFollowup();
    });
    const body = stack(
      master, summary,
      info.enabled ? el("small", "route-summary",
        el("strong", "", info.status), el("br"),
        info.pending ? "还有 " + info.pending + " 条提醒待整理。" : "暂无待整理的提醒。",
        info.last_check ? "上次检查时间为 " + info.last_check + "。" : null) : null,
      info.status?.includes("请核对")
        ? note("核对私聊中的提醒后，发送 /提醒状态 已收到 或 /提醒状态 重发。") : null,
      state.chat.bound ? null : el("small", "route-summary",
        "请在「私聊与提醒」中从列表选择本人私聊，保存后自动绑定。"),
      details,
    );
    for (const type of ["input", "change"])
      details.addEventListener(type, () => details.classList.add("edited"), { once: true });
    body.prepare = (draft) => {
      const paused = pausedFeatures(draft);
      if (draft.proactive_enabled && draft.proactive_discover && !paused.includes("proactive_discover")) {
        const issue = checkDiscovery(draft);
        if (issue) return issue;
      }
      if (draft.proactive_enabled && draft.proactive_predict && !canSuggest(draft) && !paused.includes("proactive_predict"))
        return "下一步建议需要近期活动，请选择当前私聊、设备记录、新邮件或设备加急提醒。";
      if (draft.proactive_enabled && !hasSources(draft))
        return "请选择至少一个提醒来源。";
      if (!Number.isInteger(draft.proactive_lead) || draft.proactive_lead < 1 || draft.proactive_lead > 180) {
        calendarOptions.hidden = false;
        return "请填入 1 到 180 分钟的整数。";
      }
      if (!isTime(draft.proactive_digest)) return "请选择每日简报时间。";
      try {
        new Intl.DateTimeFormat("zh-CN", { timeZone: draft.proactive_timezone });
      } catch {
        return "请检查提醒时区。";
      }
      for (const key of paused) draft[key] = false;
      if (paused.length && !hasSources(draft)) draft.proactive_enabled = false;
    };
    return body;
  }

  return { calendar, editor };
}
