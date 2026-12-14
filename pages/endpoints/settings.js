import { confirmationScope, welcome } from "./welcome.js";
import { createMailUI } from "./mail.js";
import { createProactiveUI } from "./proactive.js";

// Editors work on a private draft. Closing a dialog discards it, including new passwords.
export function createSettingsUI(ui) {
  const {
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
    example,
    randomId,
  } = ui;

  function fields(values) {
    function field(key, label, placeholder = "", type = "text") {
      const multiline = type === "list" || type === "textarea";
      const node = multiline ? el("textarea") : input();
      if (!multiline) node.type = type;
      node.placeholder = placeholder;
      node.value = type === "list" ? (values[key] || []).join("\n") : (values[key] ?? "");
      node.oninput = () => {
        if (type === "number") values[key] = node.valueAsNumber;
        else if (type === "list")
          values[key] = node.value
            .split("\n")
            .map((s) => s.trim())
            .filter(Boolean);
        else values[key] = node.value;
      };
      return el("label", "field", label, node);
    }
    const number = (key, label) => field(key, label, "", "number");
    const list = (key, label) => field(key, label, "每行一项", "list");
    const flag = (key, label) => toggle(label, values[key] === true, (on) => (values[key] = on));

    // A boolean is a presence flag. Only explicit replacement or removal sends a string.
    function secret(key, label, placeholder = "未设置") {
      const saved = values[key] === true;
      const node = input("", saved ? "已设置" : placeholder);
      node.type = "password";
      if (key === "webhook_token" && typeof values[key] === "string") node.value = values[key];
      node.autocomplete = "new-password";
      node.setAttribute("aria-label", label);
      node.oninput = () => (values[key] = node.value || saved);
      const actions = el("div", "tools");
      const title = el("div", "field-title", label, actions);
      if (key === "webhook_token") {
        actions.append(
          button(
            "随机生成",
            null,
            () => {
              node.value = randomId();
              node.oninput();
            },
            "text-link",
          ),
        );
      }
      const box = el("div", "field", title, node);
      if (saved) {
        const clear = button(
          "清除",
          null,
          () => {
            node.disabled = !node.disabled;
            node.placeholder = node.disabled ? "保存后清除" : "已设置";
            values[key] = node.disabled ? "" : node.value || true;
            clear.textContent = node.disabled ? "撤销" : "清除";
            for (const action of actions.children) if (action !== clear) action.disabled = node.disabled;
          },
          "text-link remove",
        );
        actions.append(clear);
      }
      return box;
    }
    return { field, number, list, flag, secret };
  }

  const stack = (...items) => el("div", "stack", ...items);
  const details = (title, ...items) => el("details", "manual-mcp", el("summary", "", title), stack(...items));
  const title = (text) => el("h3", "", text);
  const choices = (items, id = "id") => (items || []).map((row) => [row[id], row.label]);
  // Keep the original value even if a provider was removed or a conversation
  // falls outside the recent list. Only an explicit selection changes the draft.
  function choose(v, key, label, entries, empty, type = "text") {
    const current = v[key] ?? "";
    const labels = new Map(entries.map(([id, text]) => [String(id), text]));
    if (empty) labels.set("", empty);
    if (current !== "" && !labels.has(String(current))) labels.set(String(current), String(current));
    const custom = fields(v).field(key, type === "number" ? "自定义数值" : "手动填写" + label, "", type);
    const edit = custom.querySelector("input");
    const menu = select(Object.fromEntries(labels), String(current), label, (id) => {
      custom.hidden = id !== manual;
      if (custom.hidden) {
        v[key] = type === "number" ? Number(id) : id;
        edit.value = id;
      } else {
        edit.focus();
        edit.select();
      }
    });
    const manual = "custom-" + randomId();
    menu.add(new Option(type === "number" ? "自定义" : "手动填写", manual));
    custom.hidden = true;
    return el("div", "field", el("label", "field", label, menu), custom);
  }
  const amount = (v, key, label, options, unit) =>
    choose(v, key, label, options.map((n) => [n, unit ? n + " " + unit : String(n)]), null, "number");

  const presetZones = {
    "Asia/Shanghai": "北京时间", "Asia/Hong_Kong": "香港时间", "Asia/Taipei": "台北时间",
    "Asia/Tokyo": "日本时间", "Asia/Seoul": "韩国时间", UTC: "UTC",
    "Europe/London": "英国时间", "Europe/Paris": "中欧时间",
    "America/New_York": "美国东部时间", "America/Chicago": "美国中部时间",
    "America/Denver": "美国山地时间", "America/Los_Angeles": "美国西部时间",
  };
  function timeZone(v, key, label) {
    const zones = { ...presetZones };
    for (const name of Intl.supportedValuesOf?.("timeZone") || []) zones[name] ??= name;
    return choose(v, key, label, Object.entries(zones));
  }

  function reminderPreference(v) {
    const presets = [
      ["日常提醒", "提醒需要我处理、有具体期限或行程变动的邮件。仅在明确属于营销、促销或例行群发摘要时静默。"],
      ["待办与截止日期", "提醒需要我回复、确认、付款或在期限内处理的邮件，以及账号安全和行程变动。静默无需处理的例行报告、推广和摘要。"],
      ["会议与行程", "提醒会议邀请、时间或地点调整、预订和行程变动。保留紧急事项和账号安全提醒，静默无关推广和例行摘要。"],
      ["仅过滤推广", "只静默明确的营销或订阅推广。"],
    ];
    const current = presets.findIndex(([, text]) => text === v.mail_filter_prompt);
    const names = Object.fromEntries(presets.map(([name], i) => [i, name]));
    names.custom = "自定义";
    const custom = fields(v).field("mail_filter_prompt", "自定义提醒偏好", "", "textarea");
    const menu = select(names, current < 0 ? "custom" : String(current), "提醒偏好", (id) => {
      custom.hidden = id !== "custom";
      v.mail_filter_prompt = custom.hidden ? presets[Number(id)][1] : custom.querySelector("textarea").value;
    });
    custom.hidden = current >= 0;
    return el("div", "field", el("label", "field", "提醒偏好", menu), custom);
  }

  function many(v, key, label, rows, manual) {
    const options = new Map(rows);
    const selected = new Set((v[key] || []).map(String));
    const menu = select({}, "", label, (value) => {
      if (value) update(value, true);
    });
    const list = el("div", "picked");
    const box = el("div", "field", el("label", "field", label, menu), list);
    function update(value, add) {
      if (add) selected.add(value);
      else selected.delete(value);
      v[key] = [...selected];
      render();
    }
    function render() {
      menu.replaceChildren(new Option("请选择", ""));
      for (const [id, text] of options) if (!selected.has(id)) menu.add(new Option(text, id));
      menu.disabled = menu.options.length <= 1;
      if (menu.disabled) menu.options[0].textContent = selected.size ? "已全部选择" : "暂无可选项";
      list.replaceChildren();
      for (const id of selected) {
        const text = options.get(id) || id;
        list.append(el("div", "picked-item", el("span", "grow", text),
          control("移除 " + text, "close", () => update(id, false))));
      }
    }
    render();
    const manualValues = {};
    const extra = fields(manualValues).list("extra", manual);
    const more = details("手动添加", extra);
    box.append(more);
    box.prepare = () => {
      if (manualValues.extra?.length) v[key] = [...new Set([...selected, ...manualValues.extra])];
    };
    return box;
  }

  function owner(v, options, bound = false) {
    // An old saved pair can still be displayed without being a verified choice.
    const verified = options.owners || [];
    const pairs = [...verified];
    let active = pairs.findIndex((p) => p.umo === v.sync_owner_umo && p.id === v.sync_owner_id);
    if (active < 0 && (v.sync_owner_id || v.sync_owner_umo)) {
      active = pairs.push({ umo: v.sync_owner_umo, id: v.sync_owner_id,
        label: v.sync_owner_umo || v.sync_owner_id }) - 1;
    }
    const manual = stack(
      choose(v, "sync_owner_umo", "私聊会话", choices(options.sessions, "umo"), "请选择私聊"),
      choose(v, "sync_owner_id", "发送者 ID", choices(options.users), "请选择发送者"),
    );
    const items = { "": "未设置" };
    pairs.forEach((p, i) => (items["pair-" + i] = p.label));
    items.manual = "分别选择或手动填写";
    const hint = el("small");
    const menu = select(items, active < 0 ? "" : "pair-" + active, "本人私聊", update);
    const selected = () => menu.value.startsWith("pair-") ? pairs[Number(menu.value.slice(5))] : null;
    const group = el("div", "field", el("label", "field", "本人私聊", menu), manual, hint);
    group.canBind = () => verified.includes(selected());
    group.changesOwner = () => {
      const original = pairs[active];
      const next = menu.value === "manual" ? { umo: v.sync_owner_umo, id: v.sync_owner_id } : selected();
      return Boolean(original && (original.umo !== next?.umo || original.id !== next?.id));
    };
    function update() {
      manual.hidden = menu.value !== "manual";
      hint.textContent = bound && selected() === pairs[active] ? "本人私聊已绑定。"
        : !manual.hidden || (selected() && !group.canBind())
          ? "此身份无法自动核实，保存后请在本人私聊发送 /同步绑定。"
          : bound && !selected() ? "保存后将解除原来的私聊绑定。"
          : verified.length ? "从列表选择本人的私聊，保存后自动绑定。"
          : "尚未识别到本人私聊。可先与机器人私聊，再重新打开这里。";
    }
    update();
    group.prepare = () => {
      if (menu.value === "manual") {
        if (!v.sync_owner_umo || !v.sync_owner_id) return "请选择私聊会话和发送者。";
        return;
      }
      const pair = selected();
      v.sync_owner_umo = pair?.umo || "";
      v.sync_owner_id = pair?.id || "";
    };
    return group;
  }
  const mailUI = createMailUI(ui, fields);
  const proactiveUI = createProactiveUI(ui, {
    fields, choose, choices, timeZone, mailUI,
    openCalendarQuery: (state) => dialog("chat", "私聊与提醒", state, "chat", (form) => {
      form.calendarQuery.focus({ preventScroll: true });
      form.calendarQuery.scrollIntoView({ block: "nearest" });
    }),
  });
  const editors = {
    proactive: proactiveUI.editor,
    chat(v, state, provider, options) {
      const { flag } = fields(v);
      const identity = owner(v, options, state.chat.bound);
      const skip = flag("sync_skip_confirmation", "免二次确认");
      const skipInput = skip.querySelector("input");
      const autoFilters = flag("sync_auto_filters", "自动发布非丢弃规则");
      skip.addEventListener("change", () => { autoFilters.hidden = skipInput.checked; });
      const calendar = flag("sync_calendar_query", "允许模型按需查日历");
      const query = calendar.querySelector("input");
      const manage = state.proactive?.calendar_manage === true;
      const write = flag("sync_calendar_write", "允许模型直接增删改日程");
      const writeOption = stack(write,
        el("small", "", "模型可在本人私聊中直接新建、修改和删除可写日历的日程，无需逐次确认。"));
      const scope = el("small");
      function updateQuery() {
        const changed = identity.changesOwner();
        skipInput.disabled = changed;
        skipInput.checked = !changed && v.sync_skip_confirmation === true;
        autoFilters.hidden = skipInput.checked;
        query.disabled = !state.proactive?.calendar_connected || changed;
        query.checked = !query.disabled && v.sync_calendar_query === true;
        writeOption.hidden = !manage || !query.checked;
        write.querySelector("input").checked = !writeOption.hidden && v.sync_calendar_write === true;
        scope.textContent = !state.proactive?.calendar_connected ? "请先在「设置 → Google 日历」连接账号。"
          : changed ? "更换或解除本人私聊会关闭日历查询和写入。保存后可为新私聊重新开启。"
          : "本人私聊涉及日程安排时，模型可查询" + (manage ? "全部日历" : "主日历") +
            "的日历名、日程标题和起止时间，单次最多 7 天。主动提醒独立设置，只用主日历。" +
            (manage ? "" : "如需查询全部日历或写入，请在「Google 日历」中选择「授权日程读写」。");
      }
      query.addEventListener("change", () => {
        if (!query.checked) v.sync_calendar_write = false;
        updateQuery();
      });
      identity.addEventListener("input", updateQuery);
      identity.addEventListener("change", updateQuery);
      updateQuery();
      const box = stack(
        identity,
        options.private_check ? el("small", "", "上次检查时，" + options.private_check + "。") : null,
        title("设备操作"),
        stack(skip, el("small", "", confirmationScope)),
        flag("sync_notices", "允许向设备发送消息"),
        el("small", "", "可让模型按设备 ID 单发或广播。也可用 /发到设备 指定一台设备。"),
        details(
          "远程筛选",
          flag("sync_filters", "管理远程规则"),
          autoFilters,
          flag("sync_allow_drop", "允许设置丢弃规则"),
          el("small", "", "丢弃规则还需要接收器和设备授权，丢弃的记录无法补传。"),
        ),
        title("主动提醒"),
        flag("sync_alerts", "私聊接收加急提醒"),
        flag("sync_tasks", "允许接管已暂停的定时提醒"),
        title("记录检索"),
        stack(calendar, scope, writeOption),
        flag("sync_context", "查询设备记录"),
        flag("sync_browser", "查询最近浏览"),
        flag("sync_search_tool", "允许模型检索授权记录"),
      );
      box.prepare = identity.prepare;
      box.canBind = identity.canBind;
      box.calendarQuery = query;
      return box;
    },
    receiver(v) {
      const { field, secret } = fields(v);
      const local = stack(
        choose(v, "sync_listen_host", "监听地址", [["127.0.0.1", "本机 IPv4"], ["::1", "本机 IPv6"]]),
        amount(v, "sync_listen_port", "监听端口", [8787, 8788, 8800], ""),
      );
      const remote = stack(
        field("sync_url", "独立接收器地址", "https://sync.example.com"),
        secret("sync_token", "插件令牌"),
      );
      const mode = select(
        { local: "内置接收器", remote: "独立接收器" },
        v.sync_url || v.sync_token ? "remote" : "local",
        "连接方式",
        update,
      );
      function update() {
        local.hidden = mode.value !== "local";
        remote.hidden = !local.hidden;
      }
      update();
      const box = stack(el("label", "field", "连接方式", mode), local, remote);
      box.prepare = () => {
        if (mode.value === "local") {
          v.sync_url = "";
          if (v.sync_token) v.sync_token = "";
        } else if (!v.sync_url.trim() || !v.sync_token) {
          return "请填写独立接收器地址和插件令牌。";
        }
      };
      return box;
    },
    access(v, state) {
      const { secret } = fields(v);
      const addresses = [state.url, location.protocol === "https:" && location.origin].filter(Boolean);
      return stack(
        choose(v, "callback_base_url", "AstrBot 对外访问地址", addresses.map((url) => [url, url]), "未设置"),
        secret("astrbot_api_key", "AstrBot API Key", "完整的 API Key"),
      );
    },
    limits(v) {
      return stack(
        amount(v, "max_message_length", "单条消息最大字符数", [500, 1000, 2000, 4000, 8000, 16000], "字"),
        amount(v, "max_images", "单次最多图片数", Array.from({length: 21}, (_, n) => n), "张"),
        amount(v, "max_base64_image_mib", "单张图片大小上限", [1, 2, 5, 10, 20, 50, 100], "MiB"),
      );
    },
    sources(v, state, provider, options) {
      const { field, secret, flag } = fields(v);
      const targets = many(v, "target_umos", "推送目标", choices(options.sessions, "umo"), "推送目标 UMO");
      const box = stack(
        field("source_id", "入口 ID"),
        flag("enabled", "启用入口"),
        targets,
        secret("webhook_token", "Webhook Token"),
        field("message_prefix", "消息前缀"),
        flag("use_markdown", "使用 Markdown"),
      );
      box.prepare = targets.prepare;
      return box;
    },
    mail_accounts: mailUI.account,
    delivery(v, state, provider, options) {
      const admins = many(v, "admin_uids", "邮件管理员", choices(options.users), "管理员 UID");
      const original = v.display_timezone === "__custom__" ? v.display_timezone_custom : v.display_timezone;
      const zone = { name: original };
      const box = stack(
        choose(v, "notify_umo", "通知会话", choices(options.sessions, "umo"), "暂不推送"),
        admins,
        amount(v, "check_interval", "检查间隔", [2, 5, 10, 15, 30, 60, 120], "分钟"),
        timeZone(zone, "name", "通知时区"),
        amount(v, "max_body_length", "正文预览字数", [100, 250, 500, 1000, 2000], "字"),
      );
      box.prepare = () => {
        admins.prepare();
        if (original !== zone.name) {
          try {
            new Intl.DateTimeFormat("zh-CN", { timeZone: zone.name });
          } catch {
            return "请检查通知时区。";
          }
          v.display_timezone = Object.hasOwn(presetZones, zone.name) ? zone.name : "__custom__";
          v.display_timezone_custom = v.display_timezone === "__custom__" ? zone.name : "";
        }
      };
      return box;
    },
    intelligence(v, state, provider, options) {
      const { flag } = fields(v);
      return stack(
        flag("mail_ai_filter", "主动筛选邮件"),
        reminderPreference(v),
        flag("ai_summary", "生成邮件摘要"),
        choose(v, "ai_summary_provider_id", "摘要模型", choices(options.models), "跟随通知会话"),
        flag("inject_to_context", "将邮件通知加入下一轮私人对话"),
      );
    },
    lookup(v) {
      const box = stack(fields(v).flag("mail_context", "私聊检索邮件"), title("允许检索的邮箱"));
      const selected = new Set(v.mail_context_accounts);
      const accounts = new Map(v.mail_accounts.filter((a) => a.email && a.imap_server)
        .map((a) => [a.email, a.name ? a.name + "（" + a.email + "）" : a.email]));
      for (const email of selected) if (!accounts.has(email)) accounts.set(email, email + "（不可用）");
      if (!accounts.size) box.append(el("small", "", "请先添加邮箱"));
      for (const [email, label] of accounts) {
        const row = toggle(label, selected.has(email), (on) => {
          if (on && selected.size >= 3) {
            row.querySelector("input").checked = false;
            return fail("最多选择 3 个邮箱。");
          }
          if (on) selected.add(email);
          else selected.delete(email);
          v.mail_context_accounts = [...selected];
          fail("");
        });
        box.append(row);
      }
      return box;
    },
    lists(v) {
      const rules = (key, name) => {
        const { flag, list } = fields(v[key]);
        return details(
          name,
          flag("enable", "启用" + name),
          list("sender_rules", "发件人"),
          list("subject_rules", "主题"),
          list("body_rules", "正文"),
        );
      };
      return stack(
        amount(v, "filter_body_length", "正文匹配字数", [500, 1000, 2000, 3000, 5000, 10000], "字"),
        rules("blacklist_settings", "黑名单"),
        rules("whitelist_settings", "白名单"),
      );
    },
  };

  function edit(group, data, section, label, state, index, provider) {
    const values = structuredClone(data.values);
    const item = section === "mail_accounts" || section === "sources";
    if (item && index === undefined) {
      const initial =
        section === "sources"
          ? {
              source_id: "hook_" + randomId().slice(0, 8),
              enabled: true,
              target_umos: [],
              webhook_token: randomId(),
              message_prefix: "",
              use_markdown: false,
            }
          : {
              name: "",
              email: "",
              imap_server: "",
              imap_port: 993,
              use_ssl: true,
              password: false,
              smtp_server: "",
              smtp_port: 465,
              smtp_use_ssl: true,
              smtp_password: false,
            };
      index = values[section].push(initial) - 1;
    }
    const body = editors[section](item ? values[section][index] : values, state, provider, data.choices || {});
    const persist = (next, message = "设置已保存") => {
      // A new login does not inherit the previous mailbox's search permission.
      const original = section === "mail_accounts" && data.values.mail_accounts[index];
      if (
        original &&
        !next.mail_accounts.some((row) => row._index === original._index && row.email === original.email)
      )
        next.mail_context_accounts = next.mail_context_accounts.filter((email) => email !== original.email);
      const request = { group, revision: data.revision, values: next };
      if (section === "chat") {
        if (body.calendarQuery.disabled && (next.sync_calendar_query || next.sync_calendar_write))
          request.values = { ...next, sync_calendar_query: false, sync_calendar_write: false };
        if (body.canBind()) request.bind_owner = true;
        if (next.sync_owner_umo && next.sync_owner_id)
          return save("settings_save", request, null, (current) => ui.notify(current.chat.bound
            ? "设置已保存，已绑定本人私聊" : "已保存，请在本人私聊发送 /同步绑定"));
      }
      return save("settings_save", request, message);
    };
    const submit = (next = values, message) => {
      const issue = body.prepare?.(next);
      if (issue) return fail(issue);
      const changed = (key) => next[key] !== data.values[key];
      if (
        section === "receiver" &&
        ["sync_url", "sync_token", "sync_listen_host", "sync_listen_port"].some(changed)
      )
        return confirmAction(
          "更改接收器连接？",
          "连接会短暂中断。切换接收器后需要重新绑定私聊。",
          "确认更改",
          () => persist(next),
        );
      if (section === "chat" && state.chat.bound && (changed("sync_owner_id") || changed("sync_owner_umo"))) {
        const notice = (data.values.sync_calendar_query ? "私聊日历查询和写入权限将关闭。" : "") +
          (data.values.sync_skip_confirmation ? "免二次确认将关闭。" : "");
        if (!next.sync_owner_umo && !next.sync_owner_id)
          return confirmAction("解除私聊绑定？", "解除后将暂停发送私聊提醒。" + notice, "确认解除", () => persist(next));
        const prompt = body.canBind() ? "原绑定将失效，保存后自动绑定新私聊。"
          : "原绑定将失效，保存后请在新私聊发送 /同步绑定。";
        return confirmAction("更换私聊身份？", prompt + notice, "确认更换", () => persist(next));
      }
      if (section === "proactive" && state.proactive?.pending &&
          ["proactive_enabled", "proactive_calendar", "proactive_mail", "proactive_device"]
            .some((key) => changed(key) && !next[key]))
        return confirmAction("关闭并清空待整理内容？",
          "关闭来源会清空这一来源的待整理内容。关闭 AI 主动提醒会清空全部待整理内容。",
          "关闭并保存", () => persist(next, message), true);
      return persist(next, message);
    };
    if (section === "proactive") body.submit = submit;
    const actions = [];
    if (item && index < data.values[section].length) {
      const mail = section === "mail_accounts";
      actions.push(
        button(
          mail ? "移除邮箱" : "移除入口",
          "remove",
          () => {
            confirmAction(
              mail ? "移除邮箱？" : "移除入口？",
              mail ? "停止检查这个邮箱。邮箱中的邮件会保留。" : "这个入口将停止接收推送。",
              "移除",
              () => {
                const next = structuredClone(data.values);
                next[section].splice(index, 1);
                persist(next);
              },
              true,
            );
          },
          "text-link remove",
        ),
      );
    }
    actions.push(button("保存", "check", () => submit(), "primary"));
    show(label, body, ...actions);
    return body;
  }

  function addMail(data, state) {
    mailUI.add((provider, label) => edit("mail", data, "mail_accounts", label, state, undefined, provider));
  }

  function services(group, data, state) {
    const mail = group === "mail",
      key = mail ? "mail_accounts" : "sources";
    const add = mail ? "添加邮箱" : "添加入口";
    const open = (section, label, index) => edit(group, data, section, label, state, index);
    const addItem = () => {
      if (!mail) return open(key, add);
      addMail(data, state);
    };
    const rows = data.values[key].map((item, index) => {
      if (mail)
        return linkRow(
          "mail",
          item.name || item.email || "未命名邮箱",
          item.name ? item.email : mailUI.providerLabel(item.oauth_provider) || item.imap_server,
          () => open(key, "编辑邮箱", index),
        );
      const id = item.source_id || "未命名入口";
      const ready =
        item.webhook_token &&
        item.target_umos.length &&
        data.values.astrbot_api_key &&
        data.values.callback_base_url;
      return el(
        "div",
        "row service",
        button(id, "webhook", () => open(key, "编辑入口", index), "grow edit-source"),
        el("small", "", item.enabled ? (ready ? "正在接收" : "尚未配置") : "已停用"),
        ready ? button("调用示例", "copy", () => example(item.source_id), "text-link") : null,
        control("编辑入口 " + id, "settings", () => open(key, "编辑入口", index)),
      );
    });
    const link = (icon, label, section) => linkRow(icon, label, null, () => open(section, label));
    view.replaceChildren(
      head(
        mail ? "邮箱" : "Webhook 入口",
        button("返回设置", "back", () => navigate("settings"), "quiet"),
      ),
      panel(...rows, button(add, "add", addItem, "add-service")),
      head(mail ? "提醒与检索" : "接入设置"),
      mail
        ? panel(
            linkRow("plug", "授权应用", null, mailUI.manage),
            link("send", "邮件通知", "delivery"),
            link("filters", "主动筛选与摘要", "intelligence"),
            link("check", "黑白名单", "lists"),
            link("chat", "邮件检索", "lookup"),
          )
        : panel(link("web", "访问地址与密钥", "access"), link("settings", "消息限制", "limits")),
    );
  }
  function dialog(group, label, state, section = group, onOpen) {
    return run(async () => {
      const data = await post("settings_get", { group });
      if (section === "mail_accounts") return addMail(data, state);
      const body = edit(group, data, section, label, state);
      onOpen?.(body);
    });
  }
  return {
    calendar: proactiveUI.calendar,
    welcome: (state) => welcome(ui, state, { owner, dialog, calendar: proactiveUI.calendar }),
    dialog,
    page(group, state) {
      const loading = el("div", "empty", "正在加载…");
      view.append(loading);
      post("settings_get", { group })
        .then((data) => {
          if (loading.isConnected) services(group, data, state);
        })
        .catch(() => {
          if (loading.isConnected) loading.textContent = "加载失败，请刷新后重试。";
        });
    },
  };
}
