const byId = (id) => document.getElementById(id);
const steps = {
  create: {
    title: "Create order",
    description: "The service stores the order and the response for its idempotency key in one transaction.",
    status: (result) => `Recorded ${result.status_code}`,
  },
  replay: {
    title: "Replay request",
    description: "The same key and request body return a byte-identical response. PostgreSQL still contains one order.",
    status: (result) => `Replayed ${result.status_code}`,
  },
  link: {
    title: "Link provider order",
    description: "The payment flow reads the persisted order amount and links an ID from the simulated provider.",
    status: (result) => result.response.status,
  },
  capture: {
    title: "Apply simulated capture",
    description: "An internal fixture feeds the event processor. It records the capture and marks the order PAID.",
    status: (result) => result.payment_status,
  },
};

async function loadScenario() {
  const response = await fetch("/demo/scenario");
  if (!response.ok) {
    throw new Error("Scenario unavailable");
  }

  const scenario = await response.json();
  const buttons = document.querySelectorAll("[data-step]");

  function showStep(name) {
    const step = steps[name];
    const result = scenario[name];
    byId("step-title").textContent = step.title;
    byId("step-description").textContent = step.description;
    byId("step-status").textContent = step.status(result);
    byId("step-output").textContent = JSON.stringify(result, null, 2);
    for (const button of buttons) {
      button.setAttribute("aria-pressed", String(button.dataset.step === name));
    }
  }

  const order = scenario.create.response;
  byId("amount").textContent = new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: order.currency,
  }).format(order.amount_paise / 100);
  byId("order-count").textContent = scenario.replay.persisted_orders;
  byId("final-status").textContent = scenario.capture.order_status;

  for (const button of buttons) {
    button.addEventListener("click", () => showStep(button.dataset.step));
  }
  showStep("create");
  byId("workspace").hidden = false;
  byId("notice").hidden = true;
}

loadScenario().catch(() => {
  byId("notice").textContent = "The scenario is unavailable. Reload to try again.";
});
