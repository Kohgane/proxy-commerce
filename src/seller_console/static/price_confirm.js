// 가격 화면 전체에서 한 번에 한 작업만 대기한다. 지연된 타이머도 만료를 연장하지 않는다.
window.priceConfirm = (function () {
  let pending;
  function reset() {
    if (!pending) return;
    const {button, label, status, previous, message, timer} = pending;
    pending = null;
    clearTimeout(timer);
    button.textContent = label;
    if (status && status.textContent === message) status.textContent = previous;
  }
  document.addEventListener("click", event => {
    if (pending && !pending.button.contains(event.target)) reset();
  }, true);
  document.addEventListener("visibilitychange", reset);
  document.addEventListener("keydown", event => { if (event.key === "Escape") reset(); });
  return function (button, prompt, status, message) {
    const accepted = pending && pending.button === button && Date.now() < pending.until;
    reset();
    if (accepted) return true;
    pending = {button, status, message, label: button.textContent, previous: status?.textContent,
               until: Date.now() + 8000, timer: setTimeout(reset, 8000)};
    button.textContent = prompt;
    if (status) status.textContent = message;
    return false;
  };
})();
