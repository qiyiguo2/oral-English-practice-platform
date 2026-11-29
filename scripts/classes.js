/* classes.js · 班级页的小交互：复制邀请码。
   老师常要把邀请码发到群聊里，手机上长按选中小段文字很容易漏字符，给一个按钮。
   Clipboard API 只在 HTTPS（或 localhost）下可用，所以保留 execCommand 兜底。 */

(function () {
  function fallbackCopy(text) {
    const box = document.createElement("textarea");
    box.value = text;
    box.setAttribute("readonly", "");
    box.style.position = "fixed";
    box.style.top = "-1000px";
    document.body.appendChild(box);
    box.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (err) {
      ok = false;
    }
    box.remove();
    return ok;
  }

  document.addEventListener("click", async function (event) {
    const button = event.target.closest(".js-copy");
    if (!button) return;
    const text = button.dataset.copy || "";
    if (!text) return;

    let copied = false;
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (err) {
        copied = false;
      }
    }
    if (!copied) copied = fallbackCopy(text);

    const message = copied ? "邀请码已复制：" + text : "复制失败，请手动选中邀请码";
    if (window.Common && Common.toast) {
      Common.toast(message, copied ? "success" : "warning");
    } else {
      button.title = message;
    }
  });
})();
