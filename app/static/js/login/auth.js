document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".bc-toggle-pw").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-target");
      const input = document.getElementById(targetId);
      if (!input) return;

      const isPassword = input.type === "password";
      input.type = isPassword ? "text" : "password";
      btn.textContent = isPassword ? "Hide" : "Show";
    });
  });

  const roleCustomer = document.getElementById("roleCustomer");
  const roleOwner = document.getElementById("roleOwner");
  const ownerFields = document.getElementById("ownerFields");
  const registrationForm = document.getElementById("registerForm");
  const passwordInput = document.querySelector('input[name="password"]');
  const confirmPasswordInput = document.getElementById("confirmPassword");
  const passwordStatus = document.getElementById("passwordStatus");
  const confirmPasswordStatus = document.getElementById("confirmPasswordStatus");
  const authForm = registrationForm || confirmPasswordInput?.form;
  const storeNameInput = document.getElementById("storeName");
  const storeLocationInput = document.getElementById("storeLocation");
  const businessPermitInput = document.getElementById("businessPermit");
  const specialPasswordCharacters = "!@#$%^&*()-_=+[]{}|;:'\",.<>?/~`";

  function syncRoleFields() {
    if (!ownerFields || !roleOwner) return;
    const isOwner = roleOwner.checked;
    if (isOwner) {
      ownerFields.classList.remove("d-none");
    } else {
      ownerFields.classList.add("d-none");
    }
    if (storeNameInput) storeNameInput.required = isOwner;
    if (storeLocationInput) storeLocationInput.required = isOwner;
    if (businessPermitInput) businessPermitInput.required = isOwner;
  }

  function checkPasswordRequirements(value) {
    return {
      passwordRuleLength: Array.from(value).length >= 8,
      passwordRuleUppercase: /[A-Z]/.test(value),
      passwordRuleLowercase: /[a-z]/.test(value),
      passwordRuleNumber: /\p{Nd}/u.test(value),
      passwordRuleSpecial: Array.from(value).some((character) =>
        specialPasswordCharacters.includes(character)
      ),
    };
  }

  function updatePasswordStatus() {
    if (!passwordInput || !passwordStatus) return true;

    const requirements = checkPasswordRequirements(passwordInput.value);
    const unmetRequirements = [];
    Object.entries(requirements).forEach(([id, isMet]) => {
      const rule = document.getElementById(id);
      if (rule) rule.classList.toggle("is-met", isMet);
      if (!isMet) unmetRequirements.push(rule?.textContent?.trim() || "password rule");
    });

    if (!passwordInput.value) {
      passwordStatus.textContent = "";
      passwordInput.setAttribute("aria-invalid", "false");
      passwordStatus.classList.remove("is-invalid");
      return false;
    }

    if (unmetRequirements.length) {
      passwordStatus.textContent = `Still needed: ${unmetRequirements.join(", ")}.`;
      passwordInput.setAttribute("aria-invalid", "true");
      passwordStatus.classList.add("is-invalid");
      return false;
    }

    passwordStatus.textContent = "Password meets all requirements.";
    passwordInput.setAttribute("aria-invalid", "false");
    passwordStatus.classList.remove("is-invalid");
    return true;
  }

  function updateConfirmPasswordStatus() {
    if (!confirmPasswordInput || !passwordInput) return true;
    if (!confirmPasswordInput.value) {
      if (confirmPasswordStatus) {
        confirmPasswordStatus.textContent = "";
        confirmPasswordStatus.classList.remove("is-invalid", "is-valid");
      }
      confirmPasswordInput.setAttribute("aria-invalid", "false");
      return false;
    }

    const matches = confirmPasswordInput.value === passwordInput.value;
    if (confirmPasswordStatus) {
      confirmPasswordStatus.textContent = matches
        ? "Passwords match."
        : "Passwords do not match.";
      confirmPasswordStatus.classList.toggle("is-invalid", !matches);
      confirmPasswordStatus.classList.toggle("is-valid", matches);
    }
    confirmPasswordInput.setAttribute("aria-invalid", String(!matches));
    return matches;
  }

  if (roleCustomer && roleOwner) {
    roleCustomer.addEventListener("change", syncRoleFields);
    roleOwner.addEventListener("change", syncRoleFields);
    syncRoleFields();
  }

  passwordInput?.addEventListener("input", () => {
    updatePasswordStatus();
    if (confirmPasswordInput?.value) updateConfirmPasswordStatus();
  });
  confirmPasswordInput?.addEventListener("input", updateConfirmPasswordStatus);

  authForm?.addEventListener("submit", (event) => {
    if (registrationForm) {
      if (!registrationForm.reportValidity()) {
        event.preventDefault();
        return;
      }

      if (!updatePasswordStatus()) {
        event.preventDefault();
        passwordInput?.focus();
        return;
      }
    }

    if (!confirmPasswordInput) return;
    if (!confirmPasswordInput.value) {
      if (confirmPasswordStatus) {
        confirmPasswordStatus.textContent = "Please confirm your password.";
        confirmPasswordStatus.classList.add("is-invalid");
        confirmPasswordStatus.classList.remove("is-valid");
      }
      confirmPasswordInput.setAttribute("aria-invalid", "true");
      event.preventDefault();
      confirmPasswordInput.focus();
      return;
    }

    if (!updateConfirmPasswordStatus()) {
      event.preventDefault();
      confirmPasswordInput?.focus();
    }
  });
});
