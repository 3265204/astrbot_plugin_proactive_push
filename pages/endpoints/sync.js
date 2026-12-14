export const sourceLabels = {
  wechat: "微信", qq: "QQ", chat: "其他聊天", notifications: "普通通知",
};
export const connected = (d) => Boolean(d.default_name || d.last_sync);
// Legacy names are guesses based on the device ID, even after an upgrade.
export const platformName = (d) => /^(手机|平板|电脑|设备) \d+$/.test(d.default_name) ? "" : d.default_name;
export const unidentified = (d) => connected(d) && !d.label && !platformName(d) && !d.model;
export function deviceName(device) {
  if (device.label) return device.label;
  if (connected(device)) return platformName(device) || device.model || device.id;
  return /^(phone|laptop|desktop|tablet|device)_[0-9a-f]{1,8}$/.test(device.id) ? "待配对设备" : device.id;
}

const ruleStates = {
  none: "使用本机设置", pending: "等待设备同步", applied: "已应用",
  rejected: "设备已拒绝", superseded: "已替换", expired: "已过期",
};
const actions = { expedite: "加急上传", batch: "集中上传", drop: "丢弃" };
const conditions = { direct_mention: "提到我", text_contains: "包含关键词", any: "所有消息" };
const presets = [
  ["mention", "提到我时加急", "其他消息集中上传", "chat"],
  ["priority", "关键词加急", "会议、截止、紧急", "clock"],
  ["batch", "全部集中上传", "不加急", "sources"],
];
const keywords = ["会议", "截止", "紧急", "面试", "行程", "取件"];
const presetRules = (id) => [
  ...(id === "mention" ? [{ when: "direct_mention", action: "expedite" }] : []),
  ...(id === "priority" ? keywords.slice(0, 3).map(keywordRule) : []),
  { when: "any", action: "batch" },
];
const keywordRule = (value) => ({ when: "text_contains", value, action: "expedite" });
const ruleKey = (r) => JSON.stringify([r.when, r.value, r.action]);
const sameRules = (a, b) => a.length === b.length && a.every((r, i) => ruleKey(r) === ruleKey(b[i]));
const presetName = (rules) => presets.find(([id]) => sameRules(rules, presetRules(id)))?.[1];
export function uploadSummary(filters) {
  if (filters.status === "rejected" || filters.status === "pending") return ruleStates[filters.status];
  return filters.rules.length ? presetName(filters.rules) || filters.rules.length + " 条自定义规则" : "使用本机设置";
}

export function createSyncUI(ui) {
  const {
    el, button, control, head, panel, line, pairText, linkRow, select, input, toggle, show,
    confirmAction, save, post, run, fail, view, copy, icon, deviceGlyph, labels, mark,
  } = ui;
  const stack = (...children) => el("div", "stack", ...children);
  const subtitle = (text) => el("h3", "", text);
  const deviceTitle = (d, devices) => devices.some((p) => p.id !== d.id && deviceName(p) === deviceName(d))
    ? deviceName(d) + "（" + d.id + "）" : deviceName(d);
  const help = (title, steps) => show(title, el("ol", "steps", ...steps.map((step) => el("li", "", step))));

  const displayModes = {
    hidden: "不显示", inbox: "仅收件箱", home: "首页和收件箱", alert: "首页、收件箱和系统提醒",
  };
  function sourceOptions(state) {
    const { collectors, extra_collectors = {}, devices, context_sources, browser_enabled } = state;
    const active = devices.filter(connected);
    // Older clients may not yet have reported their platform.
    const phones = active.filter((d) => !/^(iOS|Windows|macOS|Linux)-/i.test(platformName(d)));
    const title = (id) => deviceTitle(devices.find((d) => d.id === id), devices);
    const targets = (key) => devices.filter((d) => d.receive.includes(key)).map((d) => d.id);
    const current = { collectors, extra_collectors, context_sources, browser_enabled };
    const policy = state.notification_policy;
    const categories = Object.keys(sourceLabels);
    const send = (changes, routes = {}) => {
      const previous = { ...current, routes: Object.fromEntries(Object.keys(routes).map((key) => [key, targets(key)])) };
      if (changes.notification_policy) previous.notification_policy = policy;
      return save("sources", { ...current, ...changes, routes, previous }, "数据来源已更新");
    };
    const names = (ids) => ids.map(title).join("、");
    const allocation = (id) => ({ main: collectors[id], others: extra_collectors[id] || [], to: targets(id) });
    // A collector can subscribe to other phones, never to its own uploads.
    const recipients = ({ main, others, to }) => others.length ? to : to.filter((id) => id !== main);
    const same = (a, b) => a.length === b.length && a.every((id) => b.includes(id));
    const matches = (a, b) => a.main === b.main && same(a.others, b.others) && same(a.to, b.to);
    function description(key, route = allocation(key)) {
      if (key === "browser" && !browser_enabled) return "未开启";
      const from = route.main ? names([route.main, ...route.others]) : "浏览器扩展";
      return from + " → " + (names(recipients(route)) || "AstrBot");
    }

    function route(browser = false) {
      const keys = browser ? ["browser"] : categories;
      const original = Object.fromEntries(keys.map((id) => [id, allocation(id)]));
      const separate = active.length > 1 || keys.some((id) => !matches(original[id], original[keys[0]]));
      let draft = structuredClone(original);
      let beforeUnify;
      let enabled = browser ? browser_enabled : !policy.paused;
      const list = stack();
      const display = browser ? null : select(displayModes, policy.display, "客户端显示", () => update());
      const category = browser ? null : select({ "": "全部通知", ...sourceLabels }, "", "通知类别", () => draw());
      const changed = () => enabled ? keys.filter((id) => !matches(draft[id], original[id])) : [];
      const apply = button("保存", "check", () => {
        const changes = browser ? { browser_enabled: enabled } :
          { notification_policy: { paused: !enabled, display: display.value } };
        const routes = {};
        const edited = changed();
        if (edited.length) {
          if (!browser) {
            changes.collectors = { ...collectors };
            changes.extra_collectors = { ...extra_collectors };
          }
          for (const id of beforeUnify ? keys : edited) {
            const item = draft[id];
            routes[id] = item.to;
            if (browser) continue;
            changes.collectors[id] = item.main;
            if (item.others.length) changes.extra_collectors[id] = item.others;
            else delete changes.extra_collectors[id];
          }
        }
        const updateSettings = () => send(changes, routes);
        if (browser && !enabled && browser_enabled)
          return confirmAction("停用浏览器同步？", "当前配对配置将失效，已保存的记录会保留。",
            "停用并保存", updateSettings, true);
        if (beforeUnify && edited.length)
          return confirmAction("统一收发设备？",
            "所有通知都将改为以下分配，替换原有设置。" + description(keys[0], draft[keys[0]]),
            "确认保存", updateSettings);
        return updateSettings();
      }, "primary");
      function update() {
        const policyChanged = browser ? enabled !== browser_enabled :
          enabled !== !policy.paused || display.value !== policy.display;
        apply.disabled = !changed().length && !policyChanged;
      }
      function draw() {
        update();
        list.replaceChildren();
        list.hidden = !enabled;
        if (!enabled) return;
        if (!active.length && !browser) {
          list.append(ui.pairButton(state.primary, "secondary"));
          return;
        }
        const editing = category?.value ? [category.value] : keys;
        const item = draft[editing[0]];
        const mixed = editing.some((id) => !matches(draft[id], item));
        const destinations = stack();
        function changeSet(field, id, on) {
          for (const key of editing) {
            const members = new Set(draft[key][field]);
            if (on) members.add(id);
            else members.delete(id);
            draft[key][field] = [...members];
          }
          update();
        }
        if (!browser) {
          // Each category has its own draft. Only an explicit new main
          // collector and confirmation can replace mixed settings.
          category.disabled = Boolean(beforeUnify);
          if (separate) list.append(el("label", "field", "通知类别", category));
          const options = Object.fromEntries(phones.map((d) => [d.id, title(d.id)]));
          if (!mixed) options[item.main] = title(item.main);
          const picker = select(mixed || beforeUnify ? { "": "沿用原有分配", ...options } : options,
            mixed ? "" : item.main, "主采集手机", (id) => {
              if (!id) {
                if (!beforeUnify) return;
                draft = beforeUnify;
                beforeUnify = null;
              } else if (mixed) {
                beforeUnify = structuredClone(draft);
                for (const key of editing) draft[key] = { main: id, others: [], to: [] };
              } else {
                for (const key of editing) {
                  const row = draft[key];
                  // Promote a second phone without dropping the old one.
                  row.others = row.others.map((other) => other === id ? row.main : other);
                  row.main = id;
                }
              }
              draw();
            });
          list.append(el("label", "field", "主采集手机", picker));
          if (mixed) {
            const details = el("details", "manual-mcp", el("summary", "", "查看原有分配"));
            for (const id of editing) details.append(pairText(labels[id], description(id, draft[id])));
            list.append(el("small", "", "选择单个通知类别可单独调整。更换主采集手机将统一所有类别。"), details);
            return;
          }
          const extra = devices.filter((d) => d.id !== item.main && (phones.includes(d) || item.others.includes(d.id)));
          if (extra.length) {
            list.append(subtitle("同时从其他手机读取"), el("small", "", "每台 Android 手机都需要在本机授权通知。"));
            for (const d of extra) {
              const row = toggle(title(d.id), item.others.includes(d.id), (on) => {
                changeSet("others", d.id, on);
                drawTargets();
              });
              row.querySelector("input").setAttribute("aria-label", "同时读取 " + title(d.id));
              list.append(row);
            }
          }
        }
        function drawTargets() {
          const summary = el("small", "route-summary");
          const summarize = () => {
            const to = names(recipients(item));
            summary.textContent = to ? "同步到 " + to : "仅同步到 AstrBot";
          };
          destinations.replaceChildren(subtitle("发到哪些设备"));
          if (item.others.length)
            destinations.append(el("small", "", "采集手机也可接收其他手机的通知，自己的通知不会发回。"));
          for (const d of devices) {
            if ((!item.others.length && d.id === item.main) || (!connected(d) && !item.to.includes(d.id))) continue;
            destinations.append(toggle(pairText(title(d.id), null), item.to.includes(d.id), (on) => {
              changeSet("to", d.id, on);
              summarize();
            }));
          }
          summarize();
          destinations.append(summary);
        }
        drawTargets();
        list.append(destinations);
        if (active.length === 1 && !browser)
          list.append(button("添加另一台设备", "add", () => { ui.dismiss(); ui.addDevice(); }, "secondary"));
      }
      const capture = toggle(browser ? "接收浏览记录" : "同步手机通知", enabled,
        (on) => { enabled = on; draw(); });
      draw();
      const body = stack(capture, display && el("label", "field", "客户端显示", display), list);
      if (!browser) body.classList.add("notification-routing");
      show(browser ? "浏览记录" : "手机通知", body, apply);
    }
    function history() {
      const selected = new Set(context_sources);
      const apply = button("保存", "check", () => {
        const newlyGranted = [...selected].filter((id) => !context_sources.includes(id));
        const update = () => send({ context_sources: [...selected] });
        if (newlyGranted.length)
          return confirmAction("允许检索历史记录？",
            "将开放" + newlyGranted.map((id) => labels[id]).join("、") + "，包括已保存的记录。",
            "允许并保存", update);
        return update();
      }, "primary");
      apply.disabled = true;
      show("允许检索的内容", stack(...Object.entries(labels).map(([id, label]) =>
        toggle(label, selected.has(id), (on) => {
          if (on) selected.add(id);
          else selected.delete(id);
          apply.disabled = selected.size === context_sources.length && context_sources.every((key) => selected.has(key));
        }))), apply);
    }
    const key = button("复制配对配置", "copy", () => run(async () => {
      const result = await post("browser_key");
      await copy(JSON.stringify(result.pairing));
    }), "secondary compact");
    const notificationHelp = () => help("在手机开启通知", [
      "在 Android 手机上打开「同步设置 → 本机授权」。",
      "授予通知使用权，在「允许的应用」中选择应用。",
      "打开「允许同步通知」，点「保存设置」。",
    ]);
    const browserHelp = () => help("连接浏览器", [
      "打开「浏览记录」，开启「接收浏览记录」并保存。",
      "复制配对配置，粘贴到浏览器扩展的「浏览器配对」。",
      "在扩展中选择允许同步的网站。",
    ]);
    return { route, history, description, notificationHelp, browserHelp, key };
  }

  function sources(state) {
    const { route, history, description, notificationHelp, browserHelp, key } = sourceOptions(state);
    const { notification_policy: policy, browser_enabled, context_sources } = state;
    view.append(
      head("数据来源", button("手机授权步骤", "phone", notificationHelp, "text-link")),
      panel(
        linkRow("bell", "手机通知", policy.paused ? "已暂停" : displayModes[policy.display], () => route()),
        linkRow("web", "浏览记录", description("browser"), () => route(true)),
        ui.calendarRow(),
      ),
      el("div", "buttons", browser_enabled ? key : button("连接浏览器", "web", browserHelp, "text-link")),
      head("历史检索"),
      panel(linkRow("sources", "允许检索的内容",
        context_sources.length ? "已授权 " + context_sources.length + " 类" : "未授权", history)),
    );
  }

  let filterTarget;
  function filters(state) {
    const devices = state.devices.filter(connected);
    const target = devices.find((d) => d.id === filterTarget)
      || devices.find((d) => d.id === state.collectors.notifications) || devices[0];
    filterTarget = target.id;
    const saved = state.filters_by_device[target.id];
    const name = deviceTitle(target, devices);
    let rules = structuredClone(saved.rules);
    const retry = ["rejected", "expired"].includes(saved.status);
    const publish = button("发布规则", "send", () => {
      if (rules.some((r) => r.action === "drop")) return fail("请先移除丢弃规则，或在私聊中发布。");
      if (rules.some((r, i) => r.when === "any" && i !== rules.length - 1))
        return fail("请将「所有消息」放在最后。");
      if (new Set(rules.map(ruleKey)).size !== rules.length) return fail("请移除重复的规则。");
      confirmAction(
        rules.length ? "发布到 " + name + "？" : "恢复 " + name + " 的本机设置？",
        rules.length
          ? "下次同步时，这 " + rules.length + " 条规则会替换该设备原有的上传规则。"
          : "下次同步时将清空该设备的远程规则。",
        rules.length ? "确认发布" : "确认清空",
        () => save("filters", { device: target.id, rules, revision: saved.revision }, "已发布，等待设备同步"),
      );
    }, "primary");
    const options = el("div", "presets");
    const body = panel();
    const add = button("添加规则", "add", () => editor(), "text-link");
    const reset = button("恢复本机设置", null, () => { rules = []; draw(); }, "text-link");
    const revert = button("撤销更改", null, () => { rules = structuredClone(saved.rules); draw(); }, "text-link");
    const heading = head("按顺序匹配", revert);
    const how = () => help("启用规则", [
      "在 " + name + " 上打开「同步设置 → 本机授权」。",
      "打开「接收并使用 AstrBot 规则」。需要加急时，同时打开「允许加急提醒」。",
      "使用「提到我」时，在「高级选项 → 提及标识」填入聊天里显示的称呼，例如 @小明。",
      "保存设置后，回到这里发布规则。",
    ]);
    const status = el("span", "tag");
    const switchTarget = (id) => {
      selector.value = target.id;
      const open = () => {
        ui.dismiss();
        filterTarget = id;
        view.replaceChildren();
        filters(state);
      };
      if (!sameRules(rules, saved.rules))
        return confirmAction("放弃更改？", "切换设备会放弃未发布的规则。", "放弃", open);
      open();
    };
    const selector = select(Object.fromEntries(devices.map((d) => [d.id, deviceTitle(d, devices)])),
      target.id, "应用设备", switchTarget);
    const current = panel(line(deviceGlyph(target.id), devices.length === 1 ? name : selector,
      saved.revision ? "第 " + saved.revision + " 版" : null, status));
    const mode = saved.status === "rejected" ? "查看重新启用步骤" : "查看启用步骤";
    current.append(button(mode, "right", how, "text-link reverse setup-link"));
    view.append(head("上传时机", publish), current, head("常用方案"), options, heading, body);

    function editor(index) {
      const creating = index === undefined;
      const rule = creating ? keywordRule("") : { ...rules[index] };
      const available = { ...conditions };
      if (rules.some((r, i) => r.when === "any" && i !== index)) delete available.any;
      const keyword = input(rule.value || "", "输入关键词");
      keyword.maxLength = 64;
      const choices = el("div", "word-choices");
      for (const word of keywords) {
        choices.append(button(word, null, () => { keyword.value = word; }, "secondary compact"));
      }
      const words = stack(el("label", "field", "关键词", keyword), choices);
      words.hidden = rule.when !== "text_contains";
      const kind = select(available, rule.when, "匹配条件", (value) => {
        rule.when = value;
        words.hidden = value !== "text_contains";
      });
      const action = select({ expedite: actions.expedite, batch: actions.batch }, rule.action, "处理方式");
      const apply = () => {
        if (!action.value) return fail("请选择上传方式。");
        rule.action = action.value;
        if (rule.when === "text_contains") {
          if (!keyword.value.trim()) return fail("请选择或输入关键词。");
          rule.value = keyword.value.trim();
        } else delete rule.value;
        if (rules.some((r, i) => i !== index && r.when === rule.when && r.value === rule.value))
          return fail("已有相同的匹配条件。");
        if (!creating) rules.splice(index, 1);
        if (rule.when === "any") rules.push(rule);
        else if (creating) rules.splice(rules.at(-1)?.when === "any" ? rules.length - 1 : rules.length, 0, rule);
        else rules.splice(index, 0, rule);
        ui.dismiss();
        draw();
      };
      const remove = creating ? null : button("删除规则", "remove", () => {
        rules.splice(index, 1);
        ui.dismiss();
        draw();
      }, "text-link remove");
      show(creating ? "添加规则" : "编辑规则", stack(
        el("label", "field", "匹配条件", kind), words, el("label", "field", "处理方式", action),
      ), remove, button(creating ? "添加" : "完成", "check", apply, "primary"));
    }

    function swap(from, to) {
      [rules[from], rules[to]] = [rules[to], rules[from]];
      draw();
    }
    function draw() {
      const dirty = !sameRules(rules, saved.rules);
      mark(dirty);
      status.textContent = dirty ? "尚未发布" : ruleStates[saved.status] || saved.status;
      publish.disabled = !dirty && !retry;
      publish.querySelector("span").textContent = retry && !dirty ? "重新发布" : "发布规则";
      revert.hidden = !dirty;
      reset.hidden = !rules.length;
      add.disabled = rules.length >= 32;
      options.replaceChildren();
      for (const [key, title, hint, glyph] of presets) {
        const next = presetRules(key);
        const selected = sameRules(rules, next);
        const item = el("button", "preset", icon(selected ? "check" : glyph), pairText(title, hint));
        item.type = "button";
        item.setAttribute("aria-pressed", String(selected));
        item.onclick = () => {
          if (!selected) { rules = next; draw(); }
        };
        options.append(item);
      }
      body.replaceChildren();
      const reorder = rules.filter((r) => r.when !== "any").length > 1;
      if (!rules.length) body.append(line("filters", "使用本机设置", null));
      rules.forEach((r, i) => {
        const any = r.when === "any";
        const text = r.when === "text_contains" ? "包含「" + r.value + "」" :
          any && i > 0 ? "其他消息" : conditions[r.when];
        const edit = el("button", "rule-edit grow", el("span", "number", String(i + 1)), pairText(text, actions[r.action]));
        edit.type = "button";
        edit.onclick = () => editor(i);
        const move = el("div", "tools");
        if (!any && reorder) {
          const up = control("上移第 " + (i + 1) + " 条", "up", () => swap(i, i - 1));
          const down = control("下移第 " + (i + 1) + " 条", "down", () => swap(i, i + 1));
          up.disabled = !i;
          down.disabled = !rules[i + 1] || rules[i + 1].when === "any";
          move.append(up, down);
        }
        move.append(control("编辑第 " + (i + 1) + " 条", "right", () => editor(i)));
        body.append(el("div", "row rule-line", edit, move));
      });
      body.append(el("div", "row rule-actions", add, reset));
    }
    draw();
  }
  return { sources, sourceOptions, filters };
}
