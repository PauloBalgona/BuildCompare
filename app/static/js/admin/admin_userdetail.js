function initializeUserDetail() {
  const editBtn = document.getElementById("udEditBtn");
  if (editBtn) {
    editBtn.addEventListener("click", () => {
      window.location.href = `${window.location.pathname}?edit=1`;
    });
  }
}

document.addEventListener("DOMContentLoaded", initializeUserDetail);
document.addEventListener("admin:content-updated", initializeUserDetail);