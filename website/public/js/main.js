for (const button of document.querySelectorAll("[data-copy-text]")) {
  const status = document.getElementById(button.dataset.copyStatus || "");
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.copyText || "");
      if (status) status.textContent = "Copied.";
    } catch {
      if (status) status.textContent = "Copy unavailable. Select the text and copy it manually.";
    }
  });
}

const evidence = document.querySelector("#evidence .evidence");
if (evidence && typeof window.IntersectionObserver === "function") {
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        evidence.classList.add("in-view");
        observer.unobserve(evidence);
      }
    }
  }, { threshold: 0.1 });
  observer.observe(evidence);
}
