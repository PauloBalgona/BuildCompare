const form = document.querySelector("[data-quotation-request-form]");

if (form) {
  const checkboxes = Array.from(form.querySelectorAll('input[name="store_ids"]'));
  const count = form.querySelector("[data-selection-count]");
  const summary = form.querySelector("[data-submit-summary]");
  const submit = form.querySelector("[data-submit-request]");
  const limit = Number(form.dataset.storeLimit) || checkboxes.length;

  const updateSelection = () => {
    const selected = checkboxes.filter((checkbox) => checkbox.checked).length;
    if (count) count.textContent = `${selected} selected`;
    if (summary) {
      summary.textContent = `Request will be sent to ${selected} ${selected === 1 ? "store" : "stores"}.`;
    }
    if (submit) submit.disabled = selected === 0;
    checkboxes.forEach((checkbox) => {
      checkbox.disabled = !checkbox.checked && selected >= limit;
    });
  };

  checkboxes.forEach((checkbox) => checkbox.addEventListener("change", updateSelection));
  form.addEventListener("submit", (event) => {
    if (form.dataset.submitting === "true") {
      event.preventDefault();
      return;
    }
    form.dataset.submitting = "true";
    if (submit) {
      submit.disabled = true;
      submit.textContent = "Sending request...";
    }
  });
  updateSelection();
}
