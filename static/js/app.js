document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      const submit = form.querySelector('button[type="submit"], button:not([type])');
      if (submit && form.checkValidity()) {
        submit.dataset.originalText = submit.textContent;
        submit.disabled = true;
        window.setTimeout(function () { submit.disabled = false; }, 2500);
      }
    });
  });
});
