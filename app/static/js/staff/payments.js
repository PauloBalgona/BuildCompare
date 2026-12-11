      const initializePaymentForm = () => {
        const paymentOrderSelect = document.getElementById('paymentOrder');
        const paymentAmountInput = document.getElementById('paymentAmount');
        if (!paymentOrderSelect || !paymentAmountInput) return;
      const fullAmountButton = document.querySelector('[data-payment-mode="full"]');
      const partialAmountButton = document.querySelector('[data-payment-mode="partial"]');
      const balanceDue = document.getElementById('paymentBalanceDue');
      const balanceAfter = document.getElementById('paymentBalanceAfter');
      const orderReference = document.getElementById('paymentOrderReference');
      const orderCustomer = document.getElementById('paymentOrderCustomer');
      const amountHint = document.getElementById('paymentAmountHint');
      const submitLabel = document.getElementById('paymentSubmitLabel');
      const selectedOption = () => paymentOrderSelect.options[paymentOrderSelect.selectedIndex];
      let amountMode = Number(paymentAmountInput.value) === Number(selectedOption().dataset.remaining)
        ? 'full'
        : 'partial';

      const formatCurrency = (amount) => `₱${amount.toLocaleString('en-PH', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2
      })}`;

      const updateAmountState = () => {
        const option = selectedOption();
        const due = Number(option.dataset.remaining);
        const received = Number(paymentAmountInput.value) || 0;
        const amountIsValid = received > 0 && received <= due;
        const remaining = Math.max(due - received, 0);

        paymentAmountInput.max = due.toFixed(2);
        balanceDue.textContent = formatCurrency(due);
        balanceAfter.textContent = formatCurrency(remaining);
        amountHint.classList.toggle('is-error', received > due);
        amountHint.firstChild.textContent = received > due
          ? 'Amount cannot exceed the outstanding balance. '
          : 'Balance after this payment: ';
        submitLabel.textContent = amountIsValid && remaining === 0
          ? 'Confirm full payment'
          : 'Record partial payment';
        fullAmountButton.classList.toggle('is-selected', amountMode === 'full');
        partialAmountButton.classList.toggle('is-selected', amountMode === 'partial');
        fullAmountButton.setAttribute('aria-pressed', String(amountMode === 'full'));
        partialAmountButton.setAttribute('aria-pressed', String(amountMode === 'partial'));
      };

      const updateSelectedOrder = () => {
        const selectedOption = paymentOrderSelect.selectedOptions[0];
        const remainingAmount = selectedOption ? selectedOption.dataset.remaining : null;
        if (remainingAmount) {
          orderReference.textContent = selectedOption.value;
          orderCustomer.textContent = selectedOption.dataset.customer;
          paymentAmountInput.value = remainingAmount;
          amountMode = 'full';
          updateAmountState();
        }
      };

      fullAmountButton.addEventListener('click', () => {
        amountMode = 'full';
        paymentAmountInput.value = selectedOption().dataset.remaining;
        updateAmountState();
      });
      partialAmountButton.addEventListener('click', () => {
        amountMode = 'partial';
        paymentAmountInput.value = '';
        paymentAmountInput.focus();
        updateAmountState();
      });
      paymentAmountInput.addEventListener('input', () => {
        amountMode = Number(paymentAmountInput.value) === Number(selectedOption().dataset.remaining)
          ? 'full'
          : 'partial';
        updateAmountState();
      });
      paymentOrderSelect.addEventListener('change', updateSelectedOrder);
      updateAmountState();
    };
    document.addEventListener("staff:content-updated", initializePaymentForm);
    initializePaymentForm();
