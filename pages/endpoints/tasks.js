// Only paused AstrBot tasks can be delivered by the plugin. Instructions stay local.
function displaySchedule(task) {
  const raw = task.schedule || "";
  const match = /^([0-5]?\d)\s+([01]?\d|2[0-3])\s+\*\s+\*\s+(\*|1-5|[0-7])$/.exec(raw);
  let when = raw;
  if (match) {
    const [, minute, hour, week] = match;
    const days = week === "*" ? "每天" : week === "1-5" ? "周一至周五" : "每周" + "日一二三四五六日"[week];
    when = days + " " + hour.padStart(2, "0") + ":" + minute.padStart(2, "0");
  }
  const zone = task.timezone === "Asia/Shanghai" ? "北京时间" : task.timezone || "服务器时区";
  return raw ? when + "（" + zone + "）" : "";
}

export function createTaskUI(ui) {
  const { post, save, show, dismiss, fail, run, button, el, panel, linkRow, confirmAction } = ui;
  const open = () => run(load);
  async function load() {
    const { tasks, available, allowed, bound } = await post("tasks_get");
    const content = el("div", "stack");
    if (!allowed || !bound) {
      if (!allowed) content.append(el("p", "", "请在「私聊与提醒」中允许接管已暂停的定时提醒。"));
      if (!bound) content.append(el("p", "", "请在「私聊与提醒」中从列表选择本人私聊，保存后自动绑定。"));
    } else {
      content.append(el("small", "", "仅列出本人私聊中的 AstrBot 任务。选好固定提醒并确认，再去 AstrBot 暂停原任务。查资料、调用工具等任务请保留原调度。"));
      if (!available) content.append(el("p", "", "暂时无法读取 AstrBot 的定时任务。"));
      else if (!tasks.length) content.append(el("p", "", "当前私聊还没有可接管的定时任务。"));
      if (tasks.length) content.append(panel(...tasks.map((task) => {
        const status = !task.selected ? (task.enabled ? "由 AstrBot 执行" : "已暂停")
          : task.changed ? "原任务已变更，请重新核对" : task.enabled ? "等待原任务暂停" : "由插件提醒";
        const schedule = displaySchedule(task);
        const detail = schedule ? el("span", "", schedule, el("br"), status) : status;
        return linkRow("clock", task.name, detail, () => edit(task));
      })));
    }
    show("定时任务", content, button("关闭", null, dismiss, "quiet"), button("刷新", "refresh", open, "secondary"));
  }
  function edit(task) {
    const text = Object.assign(el("textarea"), {
      value: task.text || "", maxLength: 1000, placeholder: "例如，带上资料，准备开会。",
    });
    const write = (value) => save("tasks_set", { id: task.id, revision: task.revision, text: value },
      value ? "已保存固定提醒" : "已取消接管", load);
    const content = el("div", "stack", el("strong", "", task.name),
      el("small", "", displaySchedule(task)));
    if (task.note) content.append(el("details", "manual-mcp", el("summary", "", "查看原任务说明"), el("p", "", task.note)));
    const actions = [button("返回", null, open, "quiet")];
    if (task.selected) actions.push(button("取消接管", null, () =>
      confirmAction("取消接管？", "插件将停止发送此提醒。原任务的启停状态保持不变。", "取消接管", () => write(""), true), "quiet remove"));
    if (task.schedule) {
      content.append(el("label", "field", "到点发送的文字", text),
        el("small", "", "插件只发送这段文字，跳过 AI 筛选。原任务启用时，仍由 AstrBot 运行。"));
      if (task.changed) content.append(el("small", "", "原任务已变更，请核对时间和内容后重新保存。"));
      actions.push(button("保存提醒", null, () => {
        if (!text.value.trim()) return fail("请填写固定提醒内容。");
        write(text.value.trim());
      }, "primary"));
    } else content.append(el("small", "", "原任务已不可用，请取消接管。"));
    show("固定提醒", content, ...actions);
  }
  return open;
}
