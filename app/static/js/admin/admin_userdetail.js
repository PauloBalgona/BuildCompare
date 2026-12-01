document.addEventListener("DOMContentLoaded", () => {
  const editBtn = document.getElementById("udEditBtn");
  if (editBtn) {
    editBtn.addEventListener("click", () => {
      window.location.href = `${window.location.pathname}?edit=1`;
    });
  }
});