// AstrBotPluginPage 是 AstrBot 注入插件 Page 的标准桥接对象。
// 页面通过它等待宿主初始化，并调用本插件注册的 extensions API。
const bridge = window.AstrBotPluginPage;
const content = document.getElementById("content");
const notice = document.getElementById("notice");
const template = document.getElementById("endpoint-template");
const refreshButton = document.getElementById("refresh");

async function copyText(text, button) {
  // 优先使用现代 Clipboard API；受限 WebView 中回退到选区复制。
  const original = button.textContent;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.style.position = "fixed";
    helper.style.opacity = "0";
    document.body.appendChild(helper);
    helper.select();
    document.execCommand("copy");
    helper.remove();
  }
  button.textContent = "已复制";
  window.setTimeout(() => {
    button.textContent = original;
  }, 1200);
}

function showNotice(message, kind = "warning") {
  notice.hidden = false;
  notice.className = `notice ${kind}`;
  notice.textContent = message;
}

function render(data) {
  content.replaceChildren();
  notice.hidden = true;

  if (data.api_key_invalid) {
    showNotice(
      "当前 AstrBot API Key 不是完整 Key。请重新创建并复制创建时显示的完整内容；API Key 列表中的 12 位前缀不能用于鉴权。",
    );
  } else if (!data.base_url_configured || !data.api_key_configured) {
    showNotice(
      "请先在插件配置中填写“对外访问地址”和“AstrBot API Key”，保存后刷新本页。",
    );
  }

  if (!data.endpoints.length) {
    showNotice("还没有有效入口。请在插件配置中添加 Webhook 入口。");
    return;
  }

  for (const endpoint of data.endpoints) {
    const node = template.content.cloneNode(true);
    const card = node.querySelector(".card");
    const status = node.querySelector(".status");
    const title = node.querySelector("h2");
    const target = node.querySelector(".target");
    const url = node.querySelector(".url");
    const headersJson = node.querySelector(".headers-json");
    const headersLines = node.querySelector(".headers-lines");
    const bodyJson = node.querySelector(".body-json");
    const bodyPlain = node.querySelector(".body-plain");
    const configuration = node.querySelector(".configuration");

    title.textContent = endpoint.source_id;
    target.textContent = endpoint.target_umos?.length
      ? endpoint.target_umos.join(" · ")
      : "未配置目标 UMO";
    url.value = endpoint.url;
    headersJson.value = JSON.stringify(endpoint.headers, null, 2);
    headersLines.value = endpoint.header_lines;
    bodyJson.value = endpoint.body_template;
    bodyPlain.value = endpoint.plain_body_template;

    status.classList.add(endpoint.enabled ? "enabled" : "disabled");
    card.classList.toggle("disabled", !endpoint.enabled);
    configuration.textContent = endpoint.configured
      ? endpoint.enabled
        ? "配置完整 · 正在接收"
        : "配置完整 · 当前已停用"
      : "配置不完整，请返回插件配置补充必填项";
    configuration.classList.toggle("ok", endpoint.configured);

    node
      .querySelector(".copy-url")
      .addEventListener("click", (event) =>
        copyText(endpoint.url, event.currentTarget),
      );
    node
      .querySelector(".copy-headers-json")
      .addEventListener("click", (event) =>
        copyText(headersJson.value, event.currentTarget),
      );
    node
      .querySelector(".copy-headers-lines")
      .addEventListener("click", (event) =>
        copyText(headersLines.value, event.currentTarget),
      );
    node
      .querySelector(".copy-body-json")
      .addEventListener("click", (event) =>
        copyText(bodyJson.value, event.currentTarget),
      );
    node
      .querySelector(".copy-body-plain")
      .addEventListener("click", (event) =>
        copyText(bodyPlain.value, event.currentTarget),
      );

    content.appendChild(node);
  }
}

async function load() {
  refreshButton.disabled = true;
  refreshButton.textContent = "加载中…";
  try {
    // apiGet 的路径相对于当前插件注册的扩展 API 根路径。
    const data = await bridge.apiGet("endpoints");
    render(data);
  } catch (error) {
    showNotice(`加载失败：${error.message}`, "error");
  } finally {
    refreshButton.disabled = false;
    refreshButton.textContent = "刷新";
  }
}

refreshButton.addEventListener("click", load);
await bridge.ready();
await load();
