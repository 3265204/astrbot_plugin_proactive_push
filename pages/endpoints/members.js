// Switching changes only this dashboard tab. Conversations and background work
// always use their own member, independently of the last admin selection.
export function createMemberUI(ui, change) {
  const { el, icon, input, select, panel, line, linkRow, button, show, confirmAction, fail, run, post } = ui;
  const current = (state) => state.members.find((row) => row.id === state.member_id);

  function edit(row, owners) {
    const name = input(row?.name, "如小林");
    name.maxLength = 32;
    name.oninput = () => fail("");
    const fields = el("div", "stack", el("label", "field", "成员名称", name));
    let chat;
    if (!row) {
      const options = Object.fromEntries(owners.map((entry) => [entry.umo, entry.label]));
      chat = select({ "": "稍后绑定", ...options }, "", "成员私聊");
      fields.append(
        el("label", "field", "成员私聊", chat),
        el("small", "", owners.length
          ? "保存后，提醒只发到选中的私聊。"
          : "还没有可选的私聊。请让成员先给机器人发一条私信，再回来绑定。"),
      );
    }
    function submit() {
      if (!name.value.trim()) return fail("请填写成员名称。");
      if (row) return change("member_rename", { name: name.value.trim() });
      const pair = owners.find((entry) => entry.umo === chat.value);
      return change("member_create", {
        name: name.value.trim(), umo: pair?.umo || "", sender: pair?.id || "",
      });
    }
    name.onkeydown = (e) => {
      if (e.key === "Enter" && !e.isComposing) submit();
    };
    show(row ? "修改名称" : "添加成员", fields, button("保存", "check", submit, "primary"));
    name.select();
  }

  function open(state) {
    const selected = current(state);
    const rows = state.members.map((row) => {
      if (row === selected) {
        return line("member", row.name, "当前成员",
          button("修改名称", null, () => edit(row), "text-link"));
      }
      if (row.enabled) return linkRow("member", row.name, null, () => change("member_open", { id: row.id }));
      return line("member", row.name, "已暂停",
        button("恢复成员", null, () => change("member_toggle", { id: row.id, enabled: true }), "text-link"));
    });
    const pause = () => confirmAction(
      "暂停成员？", "暂停后，" + selected.name + " 的设备同步、私聊工具和自动提醒都会停止。恢复后可继续使用原有数据和配对。",
      "确认暂停", () => change("member_toggle", { id: selected.id, enabled: false }), true,
    );
    const add = () => run(async () => edit(null, (await post("member_choices")).owners));
    show("成员管理",
      el("div", "stack member-list", panel(...rows),
        el("small", "", "每位成员单独绑定私聊、配对设备和设置提醒。")),
      selected.id === "default" ? null : button("暂停成员", null, pause, "quiet"),
      button("添加成员", "add", add, "primary"),
    );
  }

  function selector(state, activate) {
    const switcher = button(current(state).name, "member", activate, "member-switch");
    switcher.setAttribute("aria-label", "成员管理");
    switcher.append(icon("down"));
    return el("div", "member-bar", el("small", "", "当前成员"), switcher);
  }
  return { open, selector };
}
