// scripts/admin.js
// 管理员控制台的交互：所有写操作都走 fetch + JSON，页面不整页跳转；
// 上传文件名疑似拼错时，服务端回 needs_force，这里弹一次确认再带 force=1 重传。
(function () {
  "use strict";

  function alertBox() {
    return document.getElementById("admin-alert");
  }

  function showAlert(kind, message, suggestions) {
    var box = alertBox();
    if (!box) { return; }
    box.className = "alert alert-" + kind;
    box.textContent = "";
    var line = document.createElement("div");
    line.textContent = message;
    box.appendChild(line);
    if (suggestions && suggestions.length) {
      var list = document.createElement("ul");
      list.className = "mb-0 mt-1";
      suggestions.forEach(function (item) {
        var li = document.createElement("li");
        li.textContent = item;
        list.appendChild(li);
      });
      box.appendChild(list);
    }
    box.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function clearAlert() {
    var box = alertBox();
    if (box) {
      box.className = "d-none";
      box.textContent = "";
    }
  }

  async function post(url, body, isFormData) {
    var options = { method: "POST", credentials: "same-origin" };
    if (isFormData) {
      options.body = body;
    } else {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body || {});
    }
    var response = await fetch(url, options);
    var data = {};
    try { data = await response.json(); } catch (err) { /* 413 之类的 HTML 错误页 */ }
    if (!response.ok) {
      var error = new Error(data.error || ("请求失败（HTTP " + response.status + "）"));
      error.data = data;
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function reportError(error) {
    var suggestions = (error.data && error.data.suggestions) || [];
    showAlert("danger", error.message || String(error), suggestions);
  }

  function submitButton(form) {
    return form.querySelector('button[type="submit"]') || form.querySelector("button");
  }

  function fields(form) {
    var out = {};
    new FormData(form).forEach(function (value, key) {
      if (typeof value === "string") { out[key] = value; }
    });
    return out;
  }

  document.addEventListener("submit", async function (event) {
    var form = event.target;

    if (form.classList.contains("js-admin-upload")) {
      event.preventDefault();
      clearAlert();
      var fileInput = form.querySelector('input[type="file"]');
      if (!fileInput || !fileInput.files.length) {
        showAlert("warning", "请先选择一个 .wav 或 .mp3 音频文件。");
        return;
      }
      var button = submitButton(form);
      if (button) { button.disabled = true; }
      var data = new FormData(form);

      async function upload(force) {
        if (force) { data.set("force", "1"); }
        return post(form.action, data, true);
      }

      try {
        await upload(false);
        window.location.reload();
      } catch (error) {
        if (error.data && error.data.needs_force) {
          var advice = error.message;
          if (error.data.suggestions && error.data.suggestions.length) {
            advice += "\n\n最接近的写法：" + error.data.suggestions.join("、");
          }
          if (window.confirm(advice + "\n\n仍然上传？系统会按表单/词库里的正确单词改名保存。")) {
            try {
              await upload(true);
              window.location.reload();
              return;
            } catch (second) {
              reportError(second);
            }
          } else {
            showAlert("warning", error.message, error.data.suggestions);
          }
        } else {
          reportError(error);
        }
        if (button) { button.disabled = false; }
      }
      return;
    }

    if (form.classList.contains("js-admin-form")) {
      event.preventDefault();
      clearAlert();
      var saveButton = submitButton(form);
      if (saveButton) { saveButton.disabled = true; }
      try {
        await post(form.action, fields(form), false);
        window.location.reload();
      } catch (error) {
        reportError(error);
        if (saveButton) { saveButton.disabled = false; }
      }
      return;
    }

    if (form.classList.contains("js-admin-redirect")) {
      event.preventDefault();
      clearAlert();
      var createButton = submitButton(form);
      if (createButton) { createButton.disabled = true; }
      try {
        var created = await post(form.action, fields(form), false);
        window.location.href = created.url || "/admin";
      } catch (error) {
        reportError(error);
        if (createButton) { createButton.disabled = false; }
      }
      return;
    }

    if (form.classList.contains("js-admin-delete-group")) {
      event.preventDefault();
      clearAlert();
      var select = form.querySelector('select[name="group_key"]');
      if (!select || !select.value) {
        showAlert("warning", "先选择要删除的近似音组。");
        return;
      }
      if (!window.confirm("确认删除「" + select.value + "」整组？音频会移到回收站，数据库记录直接删除。")) {
        return;
      }
      var url = form.dataset.urlTemplate.replace("__KEY__", encodeURIComponent(select.value));
      try {
        var result = await post(url, {}, false);
        window.location.href = result.redirect || "/admin";
      } catch (error) {
        reportError(error);
      }
    }
  });

  document.addEventListener("click", async function (event) {
    var play = event.target.closest(".js-play");
    if (play) {
      event.preventDefault();
      var player = document.getElementById("admin-player");
      if (!player) { return; }
      player.src = play.dataset.src;
      var playing = player.play();
      if (playing && playing.catch) { playing.catch(function () {}); }
      return;
    }

    var remove = event.target.closest(".js-admin-delete");
    if (!remove) { return; }
    event.preventDefault();
    clearAlert();
    if (!window.confirm(remove.dataset.confirm || "确认删除？文件会移到回收站。")) {
      return;
    }
    remove.disabled = true;
    try {
      var payload = {};
      try { payload = JSON.parse(remove.dataset.payload || "{}"); } catch (err) { payload = {}; }
      var result = await post(remove.dataset.url, payload, false);
      if (remove.dataset.redirect) {
        window.location.href = remove.dataset.redirect;
      } else {
        window.location.reload();
      }
      return result;
    } catch (error) {
      reportError(error);
      remove.disabled = false;
    }
  });
})();
