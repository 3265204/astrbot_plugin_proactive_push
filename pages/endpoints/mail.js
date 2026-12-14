// Discovery stays local. Never infer a destination from an arbitrary email domain.
const labels = {
  qq: "QQ 邮箱",
  netease: "网易邮箱",
  google: "Gmail",
  microsoft: "Outlook",
  yahoo: "Yahoo",
  aol: "AOL",
  icloud: "iCloud 邮箱",
  imap: "IMAP",
};
const oauth = new Set(["google", "microsoft", "yahoo", "aol"]);
const loginPages = {
  google: "https://accounts.google.com/o/oauth2/v2/auth",
  microsoft: "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
  yahoo: "https://api.login.yahoo.com/oauth2/request_auth",
  aol: "https://api.login.aol.com/oauth2/request_auth",
};
const yahooAccess = "https://senders.yahooinc.com/developer/developer-access/";
const appPortals = {
  google: ["Google Cloud", "https://console.cloud.google.com/auth/clients"],
  microsoft: [
    "Microsoft 应用注册",
    "https://portal.azure.com/#blade/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
  ],
  yahoo: ["Yahoo 邮箱接入申请", yahooAccess],
  aol: ["AOL 邮箱接入申请", yahooAccess],
};
const neteasePortals = {
  "163.com": "https://mail.163.com/",
  "126.com": "https://mail.126.com/",
  "yeah.net": "https://www.yeah.net/",
};

// Only read the two credential fields from a Web application export. Endpoints
// in the file are never used for network traffic, even after the user saves.
async function googleWebClient(file, redirect) {
  if (!redirect || !file.size || file.size > 65536 || !/\.json$/i.test(file.name)) return;
  const raw = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  const parsed = JSON.parse(raw);
  const web = parsed?.web;
  if (
    !web ||
    Object.keys(parsed).length !== 1 ||
    typeof web.client_id !== "string" ||
    !/^[0-9]+(?:-[a-zA-Z0-9_-]+)?\.apps\.googleusercontent\.com$/.test(web.client_id) ||
    web.client_id.length > 2048 ||
    typeof web.client_secret !== "string" ||
    !/^[a-zA-Z0-9_-]{8,2048}$/.test(web.client_secret) ||
    !Array.isArray(web.redirect_uris) ||
    !web.redirect_uris.every((uri) => typeof uri === "string")
  )
    return;
  if (!web.redirect_uris.includes(redirect)) return { mismatch: true };
  return { id: web.client_id, secret: web.client_secret };
}

const presets = new Map();
function preset(id, domains, server, port = 465) {
  for (const domain of domains)
    presets.set(domain, {
      id,
      imap_server: "imap." + (server || domain),
      smtp_server: "smtp." + (server || domain),
      smtp_port: port,
      smtp_use_ssl: port === 465,
    });
}
preset("qq", ["qq.com", "foxmail.com", "vip.qq.com"], "qq.com");
preset("netease", ["163.com", "126.com", "yeah.net"]);
preset("icloud", ["icloud.com", "me.com", "mac.com"], "mail.me.com", 587);
preset("sina", ["sina.com", "sina.cn", "vip.sina.com", "vip.sina.cn"]);
preset("zoho", ["zoho.com", "zohomail.com"], "zoho.com");

export function createMailUI(ui, fields) {
  const {
    el,
    input,
    select,
    button,
    linkRow,
    panel,
    show,
    confirmAction,
    post,
    run,
    fail,
    dismiss,
    reload,
    copy,
    notify,
  } = ui;
  const stack = (...nodes) => el("div", "stack", ...nodes);
  const pair = (...nodes) => el("div", "field-pair", ...nodes);
  const providerLabel = (id) => labels[id] || "";

  function portal(title, url, action = title) {
    const link =
      window.top === window.self
        ? Object.assign(el("a", "mail-open", action), {
            href: url,
            rel: "noopener noreferrer",
            target: "_blank",
          })
        : button("复制" + title + "链接", "copy", () => copy(url), "text-link");
    return el("div", "mail-portal", link);
  }

  function add(openForm) {
    const options = Object.entries(labels).map(([id, label]) =>
      button(label, "right", () => (oauth.has(id) ? connect(id) : openForm(id, label)), "mail-provider"),
    );
    show("添加邮箱", el("div", "mail-grid", ...options));
  }

  function account(row, state, provider) {
    const { field, number, secret, flag } = fields(row);
    const note = field("name", "备注名", "选填");
    if (row.oauth_provider) {
      const id = row.oauth_provider;
      return stack(
        el("strong", "", row.email),
        note,
        button("重新授权", "refresh", () => connect(id, row.email), "secondary"),
      );
    }

    const simple = provider && provider !== "imap";
    const login = input(row.email || "", simple ? "账号" : "name@example.com");
    login.inputMode = "email";
    login.autocapitalize = "none";
    login.setAttribute("aria-label", "邮箱地址");
    let suffix;
    if (simple) {
      const domains = [...presets].filter(([, spec]) => spec.id === provider).map(([domain]) => domain);
      suffix = select(
        Object.fromEntries(domains.map((domain) => [domain, "@" + domain])),
        domains[0],
        "邮箱后缀",
        () => updateAddress(true),
      );
    } else {
      login.type = "email";
    }
    const address = el("div", "field", "邮箱地址", simple ? el("div", "mail-address", login, suffix) : login);
    const credential = () =>
      secret(
        "password",
        simple ? "授权码" : "IMAP 授权码",
        provider === "icloud" ? "Apple App 专用密码" : "授权码或应用专用密码",
      );
    let password = credential();
    const box = stack(address, password, simple ? null : note);
    const advanced = el("details", "manual-mcp");
    if (!simple) box.append(advanced);
    const help = simple ? el("div") : null;
    if (help) box.append(help);
    function servers() {
      advanced.replaceChildren(
        el("summary", "", "服务器设置"),
        stack(
          pair(field("imap_server", "IMAP 服务器"), number("imap_port", "端口")),
          flag("use_ssl", "IMAP SSL"),
          pair(field("smtp_server", "SMTP 服务器", "选填"), number("smtp_port", "端口")),
          flag("smtp_use_ssl", "SMTP SSL"),
          secret("smtp_password", "SMTP 授权码", "使用 IMAP 授权码"),
        ),
      );
    }

    const original = { email: row.email, password: row.password === true, smtp: row.smtp_password === true };
    let previous;
    function updateAddress(finalize) {
      const entered = login.value.trim();
      const full = /^([^@\s]+)@([^@\s]+)$/.exec(entered);
      let domain = full?.[2].toLowerCase();
      let next = entered;
      if (simple) {
        if (full && presets.get(domain)?.id === provider) {
          suffix.value = domain;
          // Never shorten an address mid-keystroke: a partial domain could match.
          if (finalize) login.value = full[1];
          next = full[1] + "@" + domain;
        } else if (!entered.includes("@")) {
          domain = suffix.value;
          next = entered ? entered + "@" + domain : "";
        }
        // An unrecognized pasted domain stays in the box and blocks submission.
        // Changing the dropdown must never silently turn it into another address.
        if (help.dataset.domain !== suffix.value) {
          help.dataset.domain = suffix.value;
          help.replaceChildren(
            provider === "icloud"
              ? portal("Apple 账户", "https://account.apple.com/", "生成 App 专用密码")
              : provider === "qq"
                ? portal("QQ 邮箱", "https://mail.qq.com/", "获取授权码")
                : portal("网易邮箱", neteasePortals[suffix.value], "获取授权码"),
          );
        }
      }
      const restore = next === original.email && (original.password || original.smtp);
      if (row.email !== next && (row.password || row.smtp_password || restore)) {
        // An empty string explicitly clears a saved value. Restore the original
        // presence flags only when the user returns to the exact same address.
        row.password = next === original.email ? original.password : "";
        row.smtp_password = next === original.email ? original.smtp : "";
        const replacement = credential();
        password.replaceWith(replacement);
        password = replacement;
        if (!simple) servers();
      }
      row.email = next;
      // Preserve custom endpoints on existing accounts. Only new ones use presets.
      if (!provider) return;
      const current = presets.get(domain);
      if (simple && current?.id !== provider) return;
      if (current === previous) {
        if (!simple && !current && !row.imap_server && next.includes("@")) advanced.open = true;
        return;
      }
      previous = current;
      Object.assign(row, {
        imap_server: current?.imap_server || "",
        imap_port: 993,
        use_ssl: true,
        smtp_server: current?.smtp_server || "",
        smtp_port: current?.smtp_port || 465,
        smtp_use_ssl: current?.smtp_use_ssl ?? true,
        smtp_password: false,
      });
      if (!simple) {
        servers();
        advanced.open = !current;
      }
    }
    if (simple) updateAddress(true);
    else servers();
    login.oninput = (event) => updateAddress(event.inputType !== "insertText" || event.data?.length > 1);
    login.onblur = () => updateAddress(true);
    box.prepare = () => {
      updateAddress(true);
      if (!/^[^@\s]+@[^@\s]+$/.test(row.email)) return "请填写完整的邮箱地址。";
      if (
        simple &&
        (!/^[A-Za-z0-9._+-]{1,64}$/.test(login.value.trim()) || presets.get(suffix.value)?.id !== provider)
      )
        return "请填写" + labels[provider] + "地址。";
      if ((provider || row.email !== original.email) && !row.password) return "请填写邮箱授权码。";
      if (!row.imap_server) {
        advanced.open = true;
        return "请填写 IMAP 服务器。";
      }
    };
    return box;
  }

  function manage() {
    run(async () => {
      const { providers } = await post("mail_apps");
      show(
        "授权应用",
        panel(
          ...providers.map((app) =>
            linkRow("plug", app.label, app.configured ? "已配置" : "未配置", () => setup(app)),
          ),
        ),
      );
    });
  }

  function connect(id, email) {
    run(async () => {
      const { providers } = await post("mail_apps");
      const app = providers.find((item) => item.id === id);
      if (!app) return fail("暂不支持这个邮箱服务。");
      if (app.configured && app.redirect_uri) await authorize(id, email);
      else setup(app, () => authorize(id, email));
    });
  }

  function callback(redirect) {
    return redirect
      ? el(
          "div",
          "field",
          el(
            "div",
            "field-title",
            "HTTPS 回调地址",
            button("复制回调地址", "copy", () => copy(redirect), "text-link"),
          ),
          el("code", "mail-redirect", redirect),
        )
      : el("small", "", "请先启用内置接收器并设置 HTTPS 访问地址。");
  }

  // Calendar uses the Google Web client, with its own redirect URI and grant.
  function setup(app, start, instructions) {
    const provider = app.id;
    if (!oauth.has(provider)) return fail("暂不支持这个服务。");
    const client = input(app.client_id);
    const secret = Object.assign(input("", app.configured ? "留空保留原密钥" : ""), {
      type: "password",
      autocomplete: "new-password",
    });
    const redirect = app.redirect_uri;
    const credentials = stack(
      el("label", "field", "Client ID", client),
      el("label", "field", "Client Secret", secret),
    );
    const status = el("small", "mail-import-state");
    status.setAttribute("role", "status");
    status.hidden = true;
    let loading = false;
    const update = (remove = false) =>
      run(async () => {
        if (loading) return;
        const client_id = remove ? "" : client.value.trim();
        const client_secret = remove ? "" : secret.value.trim();
        if (!remove && !client_id) return fail("请填写 Client ID。");
        if (!remove && !client_secret && (!app.configured || client_id !== app.client_id))
          return fail("请填写 Client Secret。");
        try {
          await post("mail_app_save", { provider, client_id, client_secret });
          app.client_id = client_id;
          app.configured = !remove;
        } finally {
          secret.value = "";
          status.hidden = true;
        }
        if (!remove && start) {
          await start();
        } else {
          dismiss();
          notify(remove ? "已删除授权应用" : "授权应用已保存");
        }
      });
    const save = button(start ? "保存并授权" : "保存", "check", () => update(), "primary");
    save.disabled = !redirect;
    client.oninput = () => {
      secret.value = "";
      status.hidden = true;
      save.disabled = !redirect;
    };
    secret.oninput = () => {
      status.hidden = true;
      save.disabled = !redirect;
    };
    const content = stack(instructions, portal(...appPortals[provider]), callback(redirect));
    if (provider === "google") {
      const picker = Object.assign(el("input"), {
        type: "file",
        accept: ".json,application/json",
        hidden: true,
      });
      picker.setAttribute("aria-label", "Google Cloud JSON 文件");
      const choose = button("选择 JSON 文件", "add", () => picker.click(), "secondary");
      choose.disabled = !redirect;
      const manual = el("details", "manual-mcp", el("summary", "", "手动填写"), credentials);
      picker.onchange = async () => {
        const file = picker.files[0];
        if (!file || loading) return;
        picker.value = "";
        // An invalid second file must not leave a prior credential ready to save.
        client.value = secret.value = "";
        loading = choose.disabled = client.disabled = secret.disabled = save.disabled = true;
        status.hidden = true;
        const imported = await googleWebClient(file, redirect).catch(() => null);
        if (!picker.isConnected) return;
        loading = choose.disabled = client.disabled = secret.disabled = false;
        if (!imported) return fail("请选择 Google Cloud 的 Web 应用 JSON 文件。");
        if (imported.mismatch) return fail("回调地址不匹配。请在 Google Cloud 登记当前回调地址。");
        client.value = imported.id;
        secret.value = imported.secret;
        manual.open = false;
        status.textContent = "已导入应用配置";
        status.hidden = save.disabled = false;
        fail("");
      };
      content.append(picker, choose, status, manual);
    } else {
      content.append(credentials);
    }
    const remove =
      app.configured && !start
        ? button(
            "删除应用",
            "remove",
            () =>
              confirmAction(
                "删除授权应用？",
                "将删除 " + app.label + " 的应用配置。",
                "删除",
                () => update(true),
                true,
              ),
            "text-link remove",
          )
        : null;
    show(app.label + " 应用设置", content, remove, save);
  }

  async function authorize(provider, email) {
    const flow = await post("mail_start", { provider });
    const title = labels[provider] + " 授权";
    login(provider, flow, {
      title,
      status: "mail_status",
      retry: () => connect(provider, email),
      ready(address, finish) {
        if (email && email.toLowerCase() !== address.toLowerCase())
          return finish("登录的邮箱与原邮箱不一致。请使用原邮箱重新授权。");
        const confirm = () =>
          run(async () => {
            await post("mail_confirm", { ticket: flow.ticket });
            dismiss();
            await reload();
            notify(email ? "已重新授权" : "邮箱已绑定");
          });
        show(
          title,
          stack(el("small", "", "确认绑定此邮箱？"), el("strong", "", address)),
          button("取消", null, dismiss, "quiet"),
          button("确认绑定", "check", confirm, "primary"),
        );
      },
    });
  }

  function login(provider, { ticket, qr, url, expires }, { title, status, retry, ready, failure }) {
    if (
      typeof url !== "string" ||
      !url.startsWith(loginPages[provider] + "?") ||
      url.includes("#") ||
      /[\s\\]/.test(url) ||
      !qr?.startsWith("data:image/png;base64,")
    )
      return fail("无法获取授权链接。");
    const picture = Object.assign(el("img", "code"), { alt: title + "二维码", src: qr });
    const time = el("time");
    const body = el("div", "qr-body", el("strong", "", "用手机扫码登录"), picture, time);
    // The Dashboard iframe cannot open popups. Keep both QR and copy available there.
    const open =
      window.top === window.self
        ? Object.assign(el("a", "mail-open", "打开授权页"), {
            href: url,
            rel: "noopener noreferrer",
            target: "_blank",
          })
        : null;
    show(
      title,
      body,
      open,
      button("复制授权链接", "copy", () => copy(url), "secondary"),
    );

    function finish(reason, help) {
      const message = el("p", "", reason);
      show(
        title,
        help ? stack(message, help) : message,
        button("重新授权", "refresh", retry, "primary"),
      );
    }

    let checking = false;
    async function check() {
      if (checking || !body.isConnected) return;
      checking = true;
      try {
        const result = await post(status, { ticket });
        if (!body.isConnected || result.status === "waiting") return;
        if (result.status === "ready" && result.email) ready(result.email, finish);
        else if (result.status === "failed" && failure) failure(result, finish);
        else finish(result.status === "expired" ? "授权已过期。" : "授权未完成。");
      } catch {
        if (body.isConnected) finish("无法获取授权状态。");
      } finally {
        checking = false;
      }
    }
    const tick = () => {
      const left = Math.ceil(expires - Date.now() / 1000);
      if (left <= 0) return finish("授权已过期。");
      time.textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") + " 后过期";
    };
    const clock = setInterval(tick, 1000);
    const polling = setInterval(check, 3000);
    const observer = new MutationObserver(() => {
      if (body.isConnected) return;
      clearInterval(clock);
      clearInterval(polling);
      observer.disconnect();
    });
    observer.observe(body.parentNode, { childList: true });
    tick();
  }

  return { add, account, manage, providerLabel, callback, setup, login, portal };
}
