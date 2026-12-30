// cs_mobile.js — 휴대폰 문의 화면: 「홈 화면에 추가」 단추

let deferredPrompt;
const installButton = document.getElementById('install-banner');

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredPrompt = e;
  if (installButton) installButton.hidden = false;
});

function installPWA() {
  if (!deferredPrompt) return;
  deferredPrompt.prompt();
  deferredPrompt.userChoice.then(() => {
    deferredPrompt = null;
    if (installButton) installButton.hidden = true;
  });
}

if (installButton) installButton.addEventListener('click', installPWA);
