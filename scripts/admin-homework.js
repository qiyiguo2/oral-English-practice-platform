/* admin-homework.js · 作业布置表单与统计页的小交互
   1) 布置页：按「练习类型」只显示对应的一组固定参数；勾「无上限」时禁用最多次数输入框。
   2) 统计页：确认前把当前选择的计算方法抄进 POST 表单，并按 issue #16 的原话弹窗确认。
   这里只做界面上的显隐/同步，真正的取值与校验都在 services/homework.py。 */
(() => {
  const form = document.getElementById("homework-form");
  if (form) {
    const select = document.getElementById("practice_type");
    const groups = Array.from(form.querySelectorAll("[data-settings]"));
    const maxInput = document.getElementById("max_attempts");
    const unlimited = document.getElementById("unlimited");

    function updateSettings() {
      const type = select ? select.value : "";
      groups.forEach(group => {
        const wanted = (group.dataset.settings || "").split(/\s+/);
        group.classList.toggle("d-none", !wanted.includes(type));
      });
    }

    function updateUnlimited() {
      if (!maxInput || !unlimited) return;
      maxInput.disabled = unlimited.checked;
      if (unlimited.checked) {
        maxInput.dataset.previous = maxInput.value;
        maxInput.value = "";
      } else if (maxInput.dataset.previous) {
        maxInput.value = maxInput.dataset.previous;
      }
    }

    if (select) {
      select.addEventListener("change", updateSettings);
      updateSettings();
    }
    if (unlimited) {
      unlimited.addEventListener("change", updateUnlimited);
      updateUnlimited();
    }
  }

  const confirmForm = document.getElementById("stats-confirm");
  if (confirmForm) {
    const preview = document.getElementById("stats-preview");
    const bestBox = document.getElementById("best-n-box");
    const methodInputs = preview
      ? Array.from(preview.querySelectorAll('input[name="method"]')) : [];

    function method() {
      const checked = methodInputs.find(input => input.checked);
      return checked ? checked.value : "all";
    }

    function updateBestBox() {
      if (!bestBox) return;
      bestBox.classList.toggle("d-none", method() !== "best");
    }

    methodInputs.forEach(input => input.addEventListener("change", updateBestBox));
    updateBestBox();

    confirmForm.addEventListener("submit", event => {
      if (preview) {
        confirmForm.querySelector('input[name="method"]').value = method();
        const best = document.getElementById("best_n");
        const pass = document.getElementById("pass_score");
        if (best) confirmForm.querySelector('input[name="best_n"]').value = best.value || "1";
        if (pass) confirmForm.querySelector('input[name="pass_score"]').value = pass.value || "60";
      }
      if (!window.confirm("本次作业将会以目前的计算方法参与总成绩计算，是否确认？")) {
        event.preventDefault();
      }
    });
  }
})();
