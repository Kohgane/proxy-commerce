/**
 * orders.js — 주문 관리 페이지 스크립트 (Phase 129)
 * - 5분 자동 폴링
 * - 동기화 버튼
 * - 운송장 입력 모달
 * - 토스트 알림
 */

"use strict";

// 5분 자동 폴링
const POLL_INTERVAL = 5 * 60 * 1000;
const REFRESH_DELAY_MS = 900;
const TYPEAHEAD_DEBOUNCE_MS = 180;
const BLUR_CLOSE_DELAY_MS = 120;
const MODAL_FOCUS_DELAY_MS = 120;
const TYPEAHEAD_LIMIT = 10;
if (document.querySelector(".od-page")) {
  setInterval(() => autoRefreshOrders(false), POLL_INTERVAL);
}
// 영어 화면에서는 사전의 말로(kt · ktn — partials/_i18n_kt.html). 한국어 화면에는 그 함수가 없어 받은 글자 그대로 쓴다.
var kt = (typeof kt === 'function') ? kt : ((ko, vars) => vars ? String(ko).replace(/\{(\w+)\}/g, (m, key) => (key in vars) ? vars[key] : m) : ko);
var ktn = (typeof ktn === 'function') ? ktn : ((ko, n, vars) => kt(ko, Object.assign({ n: n }, vars)));
const ORDER_NO_HEADER = "주문번호";   // 붙여 넣은 표의 머리글(데이터) — 옮기지 않는다
const orderLabels = JSON.parse(document.getElementById("order-labels")?.textContent || "{}");
const orderStatusName = value => orderLabels.status?.[value] || kt("상태 확인 필요");
const orderMarketName = value => orderLabels.market?.[value] || kt("기타 마켓");
// 12-31 걸어보기 7: 상태를 고르는 대화상자 안에서만 — 「취소」가 「닫기」로 읽히지 않게 「주문 취소」라고 적는다(뱃지·탭 이름은 그대로).
const orderStatusChoiceName = value => (value === "canceled" && orderLabels.status?.canceled) ? kt("주문 취소") : orderStatusName(value);
const typeaheadState = {
  activeIndex: -1,
  suggestions: [],
  debounceTimer: null,
};
let pendingBulkAction = null;
let statusSave = null;
const statusSavingOrders = new Set();
let pendingFailedStatusSelection = null;
let bulkStatusSaving = "";
let bulkStatusRevision = 0;
// 확인 창을 닫으면 그 요청은 버린다. 실행을 누른 경우는 이미 꺼내 간 뒤라 영향이 없다.
document.getElementById("bulkActionConfirmModal")?.addEventListener("hide.bs.modal", () => { pendingBulkAction = null; });

function normalizeCourierText(value) {
  // 검색 매칭을 위해 공백/하이픈/언더스코어를 제거한 정규화 문자열을 만든다.
  return String(value || "").toLowerCase().trim().replace(/[\s_-]+/g, "");
}

function loadCourierCatalog() {
  const scriptEl = document.getElementById("tm-courier-catalog");
  if (!scriptEl) return [];
  try {
    const parsed = JSON.parse(scriptEl.textContent || "[]");
    if (!Array.isArray(parsed)) return [];
    const shopify = document.getElementById("tm-shopify-names");
    if (shopify) {
      const names = JSON.parse(shopify.value);
      if (!Array.isArray(names) || names.length !== parsed.length) return [];
      parsed.forEach((row, index) => { row.shopify_name = names[index]; });
    }
    return parsed;
  } catch (_error) {
    return [];
  }
}

const COURIER_CATALOG = loadCourierCatalog();
let selectedShopifyCourier = null;

function getCourierTypeaheadElements() {
  return {
    input: document.getElementById("tm-courier"),
    listbox: document.getElementById("tm-courier-listbox"),
    trackingInput: document.getElementById("tm-tracking-no"),
  };
}

function renderCourierSuggestions() {
  const { input, listbox } = getCourierTypeaheadElements();
  if (!input || !listbox) return;

  listbox.innerHTML = "";
  const isOpen = typeaheadState.suggestions.length > 0;
  listbox.classList.toggle("d-none", !isOpen);
  input.setAttribute("aria-expanded", isOpen ? "true" : "false");

  if (!isOpen) {
    input.removeAttribute("aria-activedescendant");
    return;
  }

  typeaheadState.suggestions.forEach((courier, index) => {
    // F44-c: 쿠팡이 안 받는 택배사(합병·폐업)는 **보이되 고를 수 없다.**
    //   숨기면 「내 택배사가 왜 없지」가 되고, 그건 사유가 사라진 것이다.
    //   고를 수 있게 두면 등록이 마켓에서 거부된다 — 여기서 말해 주는 편이 빠르다.
    const cs = courier.coupang_status || {};
    const missingNaver = document.getElementById("tm-marketplace")?.value === "smartstore" && !courier.naver_code;
    const retired = missingNaver || (cs.found === true && cs.selectable === false);

    const option = document.createElement("button");
    option.type = "button";
    option.className = `list-group-item list-group-item-action${
      index === typeaheadState.activeIndex && !retired ? " active" : ""
    }${retired ? " disabled text-muted" : ""}`;
    option.id = `tm-courier-option-${index}`;
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", index === typeaheadState.activeIndex && !retired ? "true" : "false");

    if (retired) {
      option.disabled = true;
      option.setAttribute("aria-disabled", "true");
      option.dataset.retired = "1";
      option.innerHTML = "";
      const nameEl = document.createElement("span");
      nameEl.textContent = courier.name;
      const why = document.createElement("small");
      why.className = "d-block";
      why.textContent = missingNaver ? kt("스마트스토어 발송 코드 미확인") : cs.reason || kt("합병/폐업 — 쿠팡 미지원");
      option.appendChild(nameEl);
      option.appendChild(why);
    } else {
      const code = trackingCourierCode(courier);
      option.textContent = code ? courier.name + " · " + code : courier.name;
      option.addEventListener("mousedown", (event) => event.preventDefault());
      option.addEventListener("click", () => selectCourierSuggestion(index));
    }
    listbox.appendChild(option);
  });

  if (typeaheadState.activeIndex >= 0) {
    input.setAttribute("aria-activedescendant", `tm-courier-option-${typeaheadState.activeIndex}`);
  } else {
    input.removeAttribute("aria-activedescendant");
  }
}

function closeCourierSuggestions() {
  typeaheadState.activeIndex = -1;
  typeaheadState.suggestions = [];
  renderCourierSuggestions();
}

function getCourierSuggestions(query) {
  const normalizedQuery = normalizeCourierText(query);
  const rows = COURIER_CATALOG.filter((courier) => {
    const terms = Array.isArray(courier.search_terms) ? courier.search_terms : [];
    return terms.some((term) => normalizeCourierText(term).includes(normalizedQuery));
  });
  rows.sort((a, b) => a.name.localeCompare(b.name, "ko-KR"));
  return rows.slice(0, TYPEAHEAD_LIMIT);
}

function getSelectedOrderCheckboxes() {
  return Array.from(document.querySelectorAll(".order-row-chk:checked"));
}

function getSelectedOrders() {
  return getSelectedOrderCheckboxes().map((checkbox) => ({
    orderId: checkbox.dataset.orderId || checkbox.value || "",
    marketplace: checkbox.dataset.marketplace || "",
    status: checkbox.dataset.status || "",
    store: checkbox.dataset.store || "",
    trackingBlocked: checkbox.dataset.trackingBlocked === "1",
  }));
}

const orderKey = (marketplace, orderId) => JSON.stringify([marketplace, orderId]);
const orderSelectionKey = orders => JSON.stringify(orders.map(order => JSON.stringify([order.marketplace, order.orderId])).sort());
const orderTargetName = orders => orders.slice(0, 2).map(order => `${orderMarketName(order.marketplace)} · ${order.orderId}`).join(", ")
  + (orders.length > 2 ? " " + kt("외 {count}건", { count: orders.length - 2 }) : "");

function getAllowedStatusesForSelection(selectedOrders) {
  if (!selectedOrders.length) return [];
  return selectedOrders.reduce((allowed, order, index) => {
    const nextStatuses = STATUS_TRANSITIONS[order.status] || [];
    if (index === 0) return [...nextStatuses];
    return allowed.filter((status) => nextStatuses.includes(status));
  }, []);
}

// 12-31 걸어보기 14: 「배송중으로 기록」이 왜 잠겼는지 — 고른 주문 가운데 **어느 것**이 막는지, 무엇을 하면 되는지 적는다.
//   배송중으로 가는 길: 신규 → 결제완료 → 상품준비중 → 배송중. 그 길에 없는 주문은 선택에서 빼야 한다.
function shipBlockNote(selectedOrders) {
  const counts = new Map();
  selectedOrders.forEach((order) => {
    if (!(STATUS_TRANSITIONS[order.status] || []).includes("shipped")) counts.set(order.status, (counts.get(order.status) || 0) + 1);
  });
  return [...counts].map(([status, count]) => {
    const name = orderStatusName(status);
    if (status === "paid") return kt("{name} {count}건은 먼저 ‘{next}’으로 바꿔야 배송중으로 기록할 수 있어요", { name, count, next: orderStatusName("preparing") });
    if (status === "new") return kt("{name} {count}건은 먼저 ‘{first}’, ‘{second}’ 순서로 바꿔야 배송중으로 기록할 수 있어요", { name, count, first: orderStatusName("paid"), second: orderStatusName("preparing") });
    if (status === "shipped" || status === "delivered") return kt("{name} {count}건은 이미 지난 단계라 빼 주세요", { name, count });
    return kt("{name} {count}건은 배송중으로 바꿀 수 없어 빼 주세요", { name, count });
  }).join(" · ");
}

function syncOrdersSelectAllState() {
  const selectAll = document.getElementById("ordersSelectAll");
  const checkboxes = Array.from(document.querySelectorAll(".order-row-chk"));
  if (!selectAll || !checkboxes.length) return;
  const checkedCount = checkboxes.filter((checkbox) => checkbox.checked).length;
  selectAll.checked = checkedCount > 0 && checkedCount === checkboxes.length;
  selectAll.indeterminate = checkedCount > 0 && checkedCount < checkboxes.length;
}

function updateBulkActionState() {
  const selectedOrders = getSelectedOrders();
  const allowedStatuses = getAllowedStatusesForSelection(selectedOrders);
  const selectionCountEl = document.getElementById("bulkSelectionCount");
  const hintEl = document.getElementById("bulkActionHint");
  const blocked = selectedOrders.filter(order => order.trackingBlocked).length;
  const bulkTrackingButton = document.getElementById("bulkTrackingButton");
  const bulkShipButton = document.getElementById("bulkShipButton");
  const bulkStatusButton = document.getElementById("bulkStatusButton");

  if (selectionCountEl) {
    selectionCountEl.textContent = ktn("{n}건 선택", selectedOrders.length);
  }
  // 12-30 2차 감독(20): 1건 이상 고르면 일괄 처리 띠를 화면 아래에 붙인다 — 긴 목록에서 맨 아래까지 내려가지 않게.
  document.getElementById("ordersBulkBar")?.classList.toggle("od-bulk-on", selectedOrders.length > 0);
  if (bulkTrackingButton) {
    bulkTrackingButton.disabled = selectedOrders.length === 0 || blocked > 0;
    bulkTrackingButton.title = blocked ? kt("송장 전송 보류 주문을 선택에서 제외하세요.") : selectedOrders.length === 0
      ? kt("주문을 1건 이상 선택하면 일괄 운송장 등록을 사용할 수 있습니다.")
      : "";
  }
  if (bulkShipButton) {
    bulkShipButton.disabled = !allowedStatuses.includes("shipped");
    bulkShipButton.title = allowedStatuses.includes("shipped")
      ? ""
      : kt("선택한 주문을 모두 배송중으로 변경할 수는 없어요.");
  }
  if (bulkStatusButton) {
    bulkStatusButton.disabled = allowedStatuses.length === 0;
    bulkStatusButton.title = allowedStatuses.length === 0
      ? kt("함께 바꿀 수 있는 상태가 있는 주문을 선택하면 일괄 상태 변경을 사용할 수 있습니다.")
      : "";
  }
  if (pendingFailedStatusSelection && orderSelectionKey(selectedOrders) !== pendingFailedStatusSelection.selection) {
    pendingFailedStatusSelection = null;
  }
  if (hintEl) {
    const shipLockNote = bulkShipButton && bulkShipButton.disabled
      ? " · " + (shipBlockNote(selectedOrders) || kt("「배송중으로 기록」은 배송중으로 바꿀 수 있는 주문만 골랐을 때 눌러져요")) : "";
    if (!selectedOrders.length) {
      hintEl.textContent = kt("주문을 고르면 한꺼번에 처리할 수 있어요.");
    } else if (blocked) {
      hintEl.textContent = kt("송장 전송 보류 {count}건을 선택에서 제외하면 나머지 송장을 등록할 수 있습니다.", { count: blocked }) + shipLockNote;
    } else if (!allowedStatuses.length) {
      hintEl.textContent = kt("선택한 주문들의 지금 상태가 달라 함께 바꿀 수 있는 상태가 없어요.") + shipLockNote;
    } else {
      hintEl.textContent = kt("함께 바꿀 수 있는 상태: {list}", { list: allowedStatuses.map(orderStatusName).join(", ") }) + shipLockNote;
    }
    if (pendingFailedStatusSelection) renderFailedStatusSelectionButton(hintEl);
  }

  syncOrdersSelectAllState();
}

function trackingCourierCode(row) {
  const market = document.getElementById("tm-marketplace")?.value;
  if (market === "coupang") return row.coupang_code;
  if (market === "smartstore") return row.naver_code;
  return "";
}

function selectCourierSuggestion(index) {
  const { input, trackingInput } = getCourierTypeaheadElements();
  const selected = typeaheadState.suggestions[index];
  if (!input || !selected) return;
  // F44-c: 키보드(Enter)도 **같은 문을 지난다.** 버튼만 disabled로 두면
  //   마우스는 막히고 키보드는 통과한다 — 한 경로를 빠뜨리면 그리로 샌다.
  const cs = selected.coupang_status || {};
  if (cs.found === true && cs.selectable === false) return;
  if (document.getElementById("tm-marketplace")?.value === "smartstore" && !selected.naver_code) return;
  selectedShopifyCourier = selected.shopify_name ? selected : null;
  input.value = trackingCourierCode(selected) || selected.name;
  closeCourierSuggestions();
  trackingInput?.focus();
}

function scheduleCourierFilter() {
  if (typeaheadState.debounceTimer) {
    clearTimeout(typeaheadState.debounceTimer);
  }
  typeaheadState.debounceTimer = setTimeout(() => {
    const { input } = getCourierTypeaheadElements();
    const query = normalizeCourierText(input?.value || "");
    if (!query) {
      closeCourierSuggestions();
      return;
    }
    typeaheadState.suggestions = getCourierSuggestions(query);
    typeaheadState.activeIndex = typeaheadState.suggestions.length ? 0 : -1;
    renderCourierSuggestions();
  }, TYPEAHEAD_DEBOUNCE_MS);
}

function initCourierTypeahead() {
  const { input, listbox } = getCourierTypeaheadElements();
  if (!input || !listbox) return;

  input.addEventListener("input", () => {
    selectedShopifyCourier = null;
    scheduleCourierFilter();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!typeaheadState.suggestions.length) {
        scheduleCourierFilter();
        return;
      }
      typeaheadState.activeIndex = (typeaheadState.activeIndex + 1) % typeaheadState.suggestions.length;
      renderCourierSuggestions();
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!typeaheadState.suggestions.length) return;
      typeaheadState.activeIndex =
        (typeaheadState.activeIndex - 1 + typeaheadState.suggestions.length) % typeaheadState.suggestions.length;
      renderCourierSuggestions();
      return;
    }
    if (event.key === "Enter" && typeaheadState.activeIndex >= 0 && typeaheadState.suggestions.length) {
      event.preventDefault();
      selectCourierSuggestion(typeaheadState.activeIndex);
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      closeCourierSuggestions();
    }
  });
  input.addEventListener("focus", () => {
    if (normalizeCourierText(input.value)) {
      scheduleCourierFilter();
    }
  });
  input.addEventListener("blur", () => {
    setTimeout(closeCourierSuggestions, BLUR_CLOSE_DELAY_MS);
  });
  document.addEventListener("click", (event) => {
    if (!listbox.contains(event.target) && event.target !== input) {
      closeCourierSuggestions();
    }
  });
}

function initOrderSelection() {
  const selectAll = document.getElementById("ordersSelectAll");
  if (selectAll) {
    selectAll.addEventListener("change", () => {
      document.querySelectorAll(".order-row-chk").forEach((checkbox) => {
        checkbox.checked = selectAll.checked;
      });
      updateBulkActionState();
    });
  }
  document.querySelectorAll(".order-row-chk").forEach((checkbox) => {
    checkbox.addEventListener("change", updateBulkActionState);
  });
  updateBulkActionState();
}

/** 현재 URL 파라미터 유지하며 페이지 새로고침 */
function refreshOrders() {
  window.location.reload();
}

async function parseJsonSafe(response, context) {
  try {
    return await response.json();
  } catch (error) {
    // 12-31 라운드3(23): 「응답 파싱에 실패했습니다」는 판매자 말이 아니다 — 사유는 비워 두고 부른 쪽이 제 문장을 쓴다.
    console.warn(context + ": unreadable response", error);
    return { ok: false, error: "", unreadable: true };
  }
}

function getRetryHint(statusCode) {
  return "";   // 「내부 오류입니다」 같은 말은 붙이지 않는다 — 송장은 다시 보내기 전에 마켓 확인이 먼저다
}

// 머리말(원인·조치) 없이 두 문장을 그대로 잇는다.
function formatOperatorGuidance(cause, action) {
  return [cause, action].filter(Boolean).join(" ");
}

// 12-31 라운드3(23): 실패 문장 — 서버가 한국어로 준 사유(4xx)는 그대로, 답을 못 읽었거나 5xx면 정해 둔 한 문장. 브라우저 원문(`Failed to fetch`)은 싣지 않는다.
const ORDER_OFFLINE = kt("인터넷 연결을 확인하고 다시 눌러 주세요.");
const ORDER_STATUS_FAIL = kt("상태를 바꾸지 못했어요. 잠시 후 다시 눌러 주세요.");
const ORDER_SYNC_FAIL = kt("주문을 가져오지 못했어요. 잠시 후 다시 눌러 주세요.");
function orderFailText(resp, data, fallback) {
  const said = data && typeof data.error === "string" ? data.error.trim() : "";
  return said && !(resp && resp.status >= 500) ? said : fallback;
}
function orderCatchText(error, fallback) {
  console.warn("orders:", error);
  return error instanceof TypeError && /fetch|network|load failed/i.test(String(error.message)) ? ORDER_OFFLINE : fallback;
}
function orderModalOpen(id) {
  return !!document.getElementById(id)?.classList.contains("show");
}

function setInlineFeedback(element, tone, message) {
  if (!element) return;
  element.className = `pc-inline-feedback pc-inline-feedback-${tone}`;
  element.textContent = message;
  element.classList.remove("d-none");
}

function resetInlineFeedback(element) {
  if (!element) return;
  element.className = "pc-inline-feedback d-none";
  element.textContent = "";
}

function getOrderFeedbackElement(marketplace, orderId) {
  const key = `${marketplace}::${orderId}`;
  return document.querySelector(`[data-order-feedback="${key}"]`);
}

function setOrderRowFeedback(marketplace, orderId, tone, message) {
  setInlineFeedback(getOrderFeedbackElement(marketplace, orderId), tone, message);
}

function resetOrderRowFeedback(marketplace, orderId) {
  resetInlineFeedback(getOrderFeedbackElement(marketplace, orderId));
}

function setModalFeedback(elementId, tone, message) {
  setInlineFeedback(document.getElementById(elementId), tone, message);
}

function resetModalFeedback(elementId) {
  resetInlineFeedback(document.getElementById(elementId));
}

function openBulkActionConfirm({ title, summary, impact, confirmText, onConfirm }) {
  const modalEl = document.getElementById("bulkActionConfirmModal");
  if (!modalEl) return;
  const titleEl = document.getElementById("bulkActionConfirmLabel");
  const summaryEl = document.getElementById("bulkActionConfirmSummary");
  const impactEl = document.getElementById("bulkActionConfirmImpact");
  const confirmButton = document.getElementById("bulkActionConfirmButton");
  if (titleEl) titleEl.textContent = title || kt("선택 주문 실행 확인");
  if (summaryEl) summaryEl.textContent = summary || kt("선택한 주문을 처리합니다.");
  if (impactEl) impactEl.textContent = impact || kt("대상 수와 영향 범위를 확인하세요.");
  if (confirmButton) confirmButton.textContent = confirmText || kt("실행");
  pendingBulkAction = onConfirm;
  bootstrap.Modal.getOrCreateInstance(modalEl).show();
}

async function confirmBulkAction() {
  if (!pendingBulkAction) return;
  const confirmButton = document.getElementById("bulkActionConfirmButton");
  const action = pendingBulkAction;
  pendingBulkAction = null;
  if (window.setButtonLoading) {
    window.setButtonLoading(confirmButton, true, kt("실행 중…"));
  }
  bootstrap.Modal.getInstance(document.getElementById("bulkActionConfirmModal"))?.hide();
  try {
    await action();
  } finally {
    if (window.setButtonLoading) {
      window.setButtonLoading(confirmButton, false);
    }
  }
}

/** 동기화 버튼 핸들러 */
async function syncNow() {
  return runOrderSync(false);
}

let syncInFlight = false;
let orderRefreshTimer = null;

function orderWorkInProgress(completed = []) {
  // Only the unchanged selection of a fully successful batch can be discarded.
  const selected = getSelectedOrders();
  if (selected.length) {
    const key = (market, id) => JSON.stringify([market, String(id)]);
    const done = new Set(completed.map(item => key(item.marketplace, item.order_id)));
    if (selected.length !== done.size ||
        selected.some(item => !done.has(key(item.marketplace, item.orderId)))) return true;
  }
  if (document.querySelector(
    ".modal.show, .modal[aria-modal=true], dialog[open], .modal-backdrop, " +
    "#pendingScan:disabled, #pendingPanel[open] #pendingTools:not([hidden]), " +
    "#pendingPanel[open] #pendingRetry:not([hidden]), [data-sourced]:disabled, " +
    "#trackingSaveButton:disabled, #bulkTrackingSaveButton:disabled, #statusSaveButton:disabled, " +
    "#bulkStatusSaveButton:disabled, #order-cost-form [type=submit]:disabled, " +
    '[data-tracking-recheck]:disabled:not([data-recheck-done]), #pendingAge [aria-pressed="true"]:not([data-days="0"]), .od-find :focus'
  )) return true;
  for (const field of document.querySelectorAll(".od-find input, .od-find select, #pendingSearch, #pendingReview, #cdInput")) {
    if (field.type === "checkbox") {
      if (field.checked !== field.defaultChecked) return true;
    } else if (field.tagName === "SELECT") {
      const initial = Array.from(field.options).findIndex(option => option.defaultSelected);
      if (field.selectedIndex !== Math.max(0, initial)) return true;
    } else if (field.value !== field.defaultValue) return true;
  }
  return false;
}

function autoRefreshOrders(afterAction, completed) {
  if (orderRefreshTimer !== null) return;
  if (syncInFlight || document.hidden || orderWorkInProgress(completed)) {
    const notice = document.getElementById("orderRefreshNotice");
    if (notice && (afterAction || (!syncInFlight && !document.hidden))) notice.hidden = false;
    return;
  }
  refreshOrders();
}

function scheduleOrderRefresh(delay = 3500, completed = []) {
  if (orderRefreshTimer !== null) clearTimeout(orderRefreshTimer);
  orderRefreshTimer = setTimeout(() => {
    orderRefreshTimer = null;
    autoRefreshOrders(true, completed);
  }, delay);
}

function syncLoginRequired(response) {
  return response.type === "opaqueredirect" || response.status === 401 || response.status === 403;
}

function lockOrderSync(button, retry) {
  if (button) {
    button.disabled = true;
    button.textContent = kt("로그인 확인 필요");
    button.setAttribute("aria-label", button.textContent);
  }
  if (retry) {
    retry.disabled = true;
    retry.dataset.retryToken = "";
  }
  const panel = document.getElementById("orderSyncFailures");
  if (panel) panel.hidden = true;
  showToast(kt("로그인 계정이 바뀌었거나 만료됐어요. 주문 목록을 새로고침해 주세요."), "warning");
}

async function runOrderSync(retry) {
  const btn = document.getElementById("ordersSyncButton");
  const retryBtn = document.getElementById("ordersRetryFailed");
  if (btn?.disabled || (retry && (!retryBtn?.dataset.retryToken || retryBtn.disabled))) return;
  if (orderRefreshTimer !== null) {
    clearTimeout(orderRefreshTimer);
    orderRefreshTimer = null;
  }
  syncInFlight = true;
  if (retryBtn) retryBtn.disabled = true;
  let wait = 0;
  let active = false;
  let accountChanged = false;
  const scope = btn?.dataset?.syncScope;
  const spinner = document.getElementById("sync-spinner");
  if (window.setButtonLoading) {
    window.setButtonLoading(btn, true, kt("동기화 중…"));
  } else if (btn) {
    btn.disabled = true;
  }
  if (spinner) spinner.classList.remove("d-none");

  try {
    const resp = await fetch(retry ? "/seller/orders/sync/failed" : "/seller/orders/sync", {
      ...(retry ? {body: JSON.stringify({retry_token: retryBtn.dataset.retryToken})} : {}),
      method: "POST",
      redirect: "manual",
      headers: { "Content-Type": "application/json", ...(scope ? {"X-Order-Sync-Scope": scope} : {}) },
    });
    if (syncLoginRequired(resp)) {
      accountChanged = true;
      return;
    }
    const data = await resp.json();
    wait = data.retry_after;
    active = resp.status === 429 && data.sync_active === true;
    if (active) return;
    applyOrderSyncReceipt(data, retryBtn);
    if (retry && resp.status === 409) retryBtn.dataset.retryToken = "";
    const results = Object.entries(data.results || {});
    const completed = results.filter(([, value]) => value && value.status === "ok");
    const failed = results.filter(([, value]) => !value || value.status !== "ok");
    const marketName = name => name.replace(/^coupang/, kt("쿠팡")).replace(/^smartstore/, kt("스마트스토어"))
      .replace(/^11st/, kt("11번가")).replace(/^woocommerce/, kt("자체몰")).replace(/^shopify/, kt("쇼피파이"))
      .split(" · ").map(part => kt(part)).join(" · ");
    const counts = completed.map(([name, value]) => {
      const total = kt("{market}: {count}건", { market: marketName(name), count: value.fetched ?? "?" });
      return value.protected ? kt("{total} 중 기존 발송 유지 {count}건", { total, count: value.protected }) : total;
    }).join(", ");
    if (data.ok && results.length > 0 && failed.length === 0) {
      showToast(kt("동기화 완료 — {counts}", { counts }));
    } else {
      const details = failed.map(([name, value]) => (marketName(name) + ": " + (value?.error || kt("확인 실패")))).join(", ");
      showToast(kt("동기화 미완료 — {details}", { details: details || data.error || kt("결과를 확인할 수 없습니다") }) + (counts ? " / " + kt("완료: {counts}", { counts }) : ""), "danger");
    }
    if (data.ok && completed.length > 0) {
      scheduleOrderRefresh();
    } else if (completed.length || results.some(([, value]) => value?.status === "partial")) {
      const notice = document.getElementById("orderAutoPause");
      if (notice) {
        const check = document.createElement("button");
        check.type = "button";
        check.className = "btn btn-ghost btn-sm";
        check.textContent = kt("목록 새로고침");
        check.onclick = refreshOrders;
        notice.replaceChildren(kt("일부만 동기화됐어요. 목록을 새로고침해 주문과 자동 불러오기 상태를 확인하세요.") + " ", check);
      }
    }
  } catch (e) {
    showToast(orderCatchText(e, ORDER_SYNC_FAIL), "danger");
  } finally {
    if (window.setButtonLoading) {
      window.setButtonLoading(btn, false);
    } else if (btn) {
      btn.disabled = false;
    }
    if (spinner) spinner.classList.add("d-none");
    if (retryBtn) retryBtn.disabled = !retryBtn.dataset.retryToken;
    syncInFlight = false;
    if (accountChanged) lockOrderSync(btn, retryBtn);
    else if (active) followOrderSync(btn);
    else startOrderSyncWait(btn, wait);
  }
}

function startOrderSyncWait(button, seconds) {
  if (!button || !Number.isInteger(seconds) || seconds <= 0 || seconds > 60) return;
  const retryBtn = document.getElementById("ordersRetryFailed");
  if (retryBtn) retryBtn.disabled = true;
  const original = Array.from(button.childNodes);
  const label = button.getAttribute("aria-label");
  const end = Date.now() + seconds * 1000;
  button.disabled = true;
  function tick() {
    const remaining = end - Date.now();
    if (remaining <= 0) {
      button.replaceChildren(...original);
      if (label === null) button.removeAttribute("aria-label");
      else button.setAttribute("aria-label", label);
      button.disabled = false;
      if (retryBtn) retryBtn.disabled = !retryBtn.dataset.retryToken;
      return;
    }
    button.textContent = kt("동기화 대기 {sec}초", { sec: Math.ceil(remaining / 1000) });
    button.setAttribute("aria-label", button.textContent);
    setTimeout(tick, Math.min(1000, remaining));
  }
  tick();
}

document.getElementById("ordersRetryFailed")?.addEventListener("click", () => runOrderSync(true));
const orderSyncButton = document.getElementById("ordersSyncButton");
if (orderSyncButton?.dataset?.syncActive) followOrderSync(orderSyncButton);
else startOrderSyncWait(orderSyncButton, Number(orderSyncButton?.dataset?.syncWait));

function applyOrderSyncReceipt(data, retryBtn) {
  if (retryBtn && Array.isArray(data.sync_failures)) retryBtn.dataset.retryToken = data.sync_retry_token || "";
  if (Array.isArray(data.sync_failures)) {
    const panel = document.getElementById("orderSyncFailures");
    if (panel) {
      const links = Array.from(panel.querySelectorAll("[data-sync-market]"));
      links.forEach(link => { link.hidden = !data.sync_failures.includes(link.dataset.syncMarket); });
      panel.hidden = !links.some(link => !link.hidden);
      const frequency = document.querySelector("[data-auto-frequency]");
      if (frequency) frequency.hidden = !panel.hidden;
    }
  }
  if (typeof data.last_sync === "string") {
    const label = document.querySelector("[data-order-last-sync]");
    if (label) label.textContent = kt("마지막 동기화 {when}", { when: data.last_sync });
  }
}

function followOrderSync(button) {
  const panel = document.getElementById("orderSyncFailures");
  const scope = panel?.dataset.syncScope;
  if (!button) return;
  syncInFlight = true;
  const retry = document.getElementById("ordersRetryFailed");
  const original = Array.from(button.childNodes);
  const label = button.getAttribute("aria-label");
  button.disabled = true;
  if (retry) retry.disabled = true;
  button.textContent = kt("주문 수집 중…");
  button.setAttribute("aria-label", button.textContent);
  async function check() {
    if (!button.isConnected) {
      syncInFlight = false;
      return;
    }
    if (document.hidden) return setTimeout(check, 10000);
    let wait = 0;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch("/seller/orders/sync/status", {
        method: "GET", cache: "no-store", redirect: "manual", signal: controller.signal,
        headers: scope ? {"X-Order-Sync-Scope": scope} : {},
      });
      if (syncLoginRequired(response)) {
        syncInFlight = false;
        lockOrderSync(button, retry);
        return;
      }
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (data.active === true) return setTimeout(check, 10000);
      if (data.active !== false || !Number.isInteger(data.retry_after) ||
          data.retry_after < 0 || data.retry_after > 60) throw new Error();
      wait = data.retry_after;
      if (scope) applyOrderSyncReceipt(data, retry);
      if (scope && data.orders_updated === true) {
        scheduleOrderRefresh();
      } else {
        showToast(kt("진행 중인 수집이 없어요. 목록을 새로고침해 결과를 확인하세요."), "info");
      }
    } catch {
      showToast(kt("수집 상태를 확인하지 못했어요. 목록을 새로고침해 주세요."), "warning");
    } finally {
      clearTimeout(timer);
    }
    syncInFlight = false;
    button.replaceChildren(...original);
    if (label === null) button.removeAttribute("aria-label");
    else button.setAttribute("aria-label", label);
    button.disabled = false;
    if (retry) retry.disabled = !retry.dataset.retryToken;
    startOrderSyncWait(button, wait);
  }
  setTimeout(check, 10000);
}

/** 운송장 모달 열기 */
// A shared dialog can be reopened for another order while a POST is outstanding.
let trackingSave = null;
// Both dispatch paths share the same per-page guard. A lost reply never releases it.
const trackingLocks = new Set();
const trackingKey = (market, id) => JSON.stringify([market, String(id)]);

function trackingLockMessage(market, id) {
  return [orderMarketName(market), id, kt("이미 전송을 요청했어요. 마켓에서 등록 여부를 확인하세요.")].join(" · ");
}

function showTrackingReview(elementId, market, id, message = "") {
  setModalFeedback(elementId, "warning", message || trackingLockMessage(market, id));
  const link = document.createElement("a");
  link.href = "/seller/orders?" + new URLSearchParams({marketplace: market, search: id});
  link.className = "d-block mt-2";
  link.textContent = kt("해당 주문 확인 →");
  document.getElementById(elementId).append(link);
}

// seller.js also defines showToast for the upload page. Target the order toast explicitly.
function trackingToast(message, tone) {
  if (window.showGlobalToast) {
    window.showGlobalToast(message, tone, {toastId: "toast", bodyId: "toast-msg"});
  } else {
    showToast(message, tone);
  }
}

function openTrackingModal(marketplace, orderId) {
  if (trackingSave?.marketplace === marketplace && trackingSave.orderId === String(orderId)) {
    trackingToast(kt("이 주문의 송장 등록 결과를 기다리고 있어요."), "warning");
    return;
  }
  if (trackingLocks.has(trackingKey(marketplace, orderId))) {
    trackingToast(trackingLockMessage(marketplace, orderId), "warning");
    return;
  }
  document.getElementById("trackingSaveButton").hidden = false;
  document.querySelector("#trackingModal .modal-title").textContent =
    kt("운송장 등록") + " · " + orderMarketName(marketplace) + " · " + orderId;
  document.getElementById("tm-courier").disabled = false;
  document.getElementById("tm-tracking-no").disabled = false;
  if (trackingSave) {
    document.getElementById("trackingSaveButton").textContent = kt("이전 주문 처리 중…");
  }
  document.getElementById("tm-marketplace").value = marketplace;
  document.getElementById("tm-order-id").value = orderId;
  selectedShopifyCourier = null;
  document.getElementById("tm-courier").value = "";
  document.getElementById("tm-tracking-no").value = "";
  resetModalFeedback("trackingModalFeedback");
  resetOrderRowFeedback(marketplace, orderId);
  closeCourierSuggestions();
  const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById("trackingModal"));
  modal.show();
  setTimeout(() => document.getElementById("tm-courier")?.focus(), MODAL_FOCUS_DELAY_MS);
}

// Restore only drafts explicitly stopped before dispatch. Never reuse preview tokens.
function offerUnsentTracking(requested, results, pasted) {
  const hint = document.getElementById("bulkActionHint");
  const rows = requested.filter((_, i) => results[i].tracking_not_sent === true);
  if (!hint || !rows.length) return;
  const selection = orderSelectionKey(requested.map(row => ({
    marketplace: row.marketplace, orderId: row.order_id
  })));
  if (orderSelectionKey(getSelectedOrders()) !== selection) return;
  const drafts = new Map(rows.map(row => [trackingKey(row.marketplace, row.order_id), row]));
  const button = document.createElement("button");
  button.type = "button";
  button.id = "reviewUnsentTracking";
  button.className = "btn btn-primary btn-sm";
  button.textContent = kt("전송 전 차단 {count}건만 선택해 다시 검토", { count: rows.length });
  button.onclick = () => {
    const selected = getSelectedOrders();
    if (!button.isConnected || orderSelectionKey(selected) !== selection ||
        selected.some(row => row.trackingBlocked && drafts.has(trackingKey(row.marketplace, row.orderId))) ||
        [...drafts.keys()].some(key => trackingLocks.has(key))) {
      button.remove();
      return;
    }
    for (const box of getSelectedOrderCheckboxes()) {
      box.checked = drafts.has(trackingKey(box.dataset.marketplace, box.dataset.orderId || box.value));
    }
    updateBulkActionState();
    openBulkTrackingModal();
    if (pasted) {
      document.getElementById("btm-paste").value = rows.map(row =>
        [row.order_id, row.courier, row.tracking_no].join("\t")).join("\n");
    } else {
      document.getElementById("btm-courier").value = rows[0].courier;
      for (const input of document.querySelectorAll("#bulkTrackingRows .bulk-tracking-no")) {
        input.value = drafts.get(trackingKey(input.dataset.marketplace, input.dataset.orderId)).tracking_no;
      }
    }
  };
  hint.prepend(button, " ");
}

function openBulkTrackingModal() {
  document.getElementById("reviewUnsentTracking")?.remove();
  const selectedOrders = getSelectedOrders();
  if (!selectedOrders.length) {
    showToast(formatOperatorGuidance(kt("선택된 주문이 없습니다."), kt("주문을 1건 이상 선택한 뒤 다시 시도하세요.")), "warning");
    return;
  }

  const rowsEl = document.getElementById("bulkTrackingRows");
  const summaryEl = document.getElementById("bulkTrackingSelectionSummary");
  const courierInput = document.getElementById("btm-courier");
  if (!rowsEl || !summaryEl || !courierInput) return;

  resetModalFeedback("bulkTrackingModalFeedback");
  summaryEl.textContent = kt("{count}건 선택 · 송장을 붙여넣거나 직접 입력한 뒤 전송 내용을 확인하세요.", { count: selectedOrders.length });
  document.getElementById("btm-paste").value = "";
  resetTrackingPreview();
  courierInput.value = "";
  rowsEl.replaceChildren();
  selectedOrders.forEach((order) => {
    const group = document.createElement("div");
    group.className = "input-group input-group-sm";

    const label = document.createElement("span");
    label.className = "input-group-text";
    label.textContent = [orderMarketName(order.marketplace), order.store, order.orderId].filter(Boolean).join(" · ");

    const input = document.createElement("input");
    input.type = "text";
    input.className = "form-control bulk-tracking-no";
    input.dataset.orderId = order.orderId;
    input.dataset.marketplace = order.marketplace;
    input.placeholder = kt("운송장 번호");
    input.setAttribute("aria-label", kt("{id} 운송장 번호", { id: order.orderId }));

    group.append(label, input);
    rowsEl.appendChild(group);
  });

  const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById("bulkTrackingModal"));
  modal.show();
  setTimeout(() => document.getElementById("btm-paste")?.focus(), MODAL_FOCUS_DELAY_MS);
}

/** 운송장 저장 */
async function saveTracking() {
  if (trackingSave) return;
  const marketplace = document.getElementById("tm-marketplace").value;
  const orderId = document.getElementById("tm-order-id").value;
  const key = trackingKey(marketplace, orderId);
  if (trackingLocks.has(key)) {
    showTrackingReview("trackingModalFeedback", marketplace, orderId);
    return;
  }
  // 저장 시에는 사용자가 입력한 free text를 유지하되 앞뒤 공백만 제거한다.
  const typed = document.getElementById("tm-courier").value;
  const courier = marketplace === "shopify" && selectedShopifyCourier?.name === typed
    ? selectedShopifyCourier.shopify_name : unwrapPasteCell(typed);
  const trackingInput = document.getElementById("tm-tracking-no");
  let trackingNo = "";
  resetModalFeedback("trackingModalFeedback");
  try {
    trackingNo = cleanTrackingInput(trackingInput.value);
    trackingInput.value = trackingNo;
  } catch (error) {
    const message = trackingInputNotice(error);
    setModalFeedback("trackingModalFeedback", "warning", message);
    trackingToast(message, "warning");
    return;
  }

  if (!courier) {
    const message = formatOperatorGuidance(kt("택배사가 비어 있습니다."), kt("택배사를 입력한 뒤 다시 저장하세요."));
    setModalFeedback("trackingModalFeedback", "warning", message);
    trackingToast(message, "warning");
    return;
  }
  if (!trackingNo) {
    const message = formatOperatorGuidance(kt("운송장 번호가 비어 있습니다."), kt("번호를 입력한 뒤 다시 저장하세요."));
    setModalFeedback("trackingModalFeedback", "warning", message);
    trackingToast(message, "warning");
    return;
  }

  const saveButton = document.getElementById("trackingSaveButton");
  const originalText = saveButton.textContent;
  const current = () => document.getElementById("tm-marketplace").value === marketplace &&
    document.getElementById("tm-order-id").value === orderId;
  function report(tone, message) {
    setOrderRowFeedback(marketplace, orderId, tone, message);
    if (current()) {
      if (tone !== "success") setModalFeedback("trackingModalFeedback", tone, message);
      trackingToast(tone === "success" ? kt("운송장이 등록되었습니다.") : message, tone);
    } else {
      trackingToast(orderMarketName(marketplace) + " · " + orderId + " · " + message, tone);
    }
  }

  trackingSave = {marketplace, orderId};
  document.getElementById("reviewUnsentTracking")?.remove();
  trackingLocks.add(key);
  clearTimeout(typeaheadState.debounceTimer);
  closeCourierSuggestions();
  document.getElementById("tm-courier").disabled = true;
  document.getElementById("tm-tracking-no").disabled = true;
  if (window.setButtonLoading) window.setButtonLoading(saveButton, true, kt("저장 중…"));
  else saveButton.disabled = true;

  try {
    const resp = await fetch(`/seller/orders/${encodeURIComponent(marketplace)}/${encodeURIComponent(orderId)}/tracking`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ courier, tracking_no: trackingNo }),
    });
    const data = await parseJsonSafe(resp, "tracking");
    if (!consistentTrackingRow(data) || (data.ok && !resp.ok) || data.unreadable) {
      report("danger", trackingCheckMessage());
      return;
    }
    if (!data.ok && !data.tracking_unknown && (data.tracking_not_sent || resp.status < 500)) {
      trackingLocks.delete(key);
    }
    if (data.tracking_unknown || data.tracking_not_sent) {
      report("warning", data.error);
      return;
    }
    if (!resp.ok || data.ok !== true) {
      const retryHint = getRetryHint(resp.status);
      const message = formatOperatorGuidance(data.error || kt("운송장 등록에 실패했습니다."), (kt("재전송 전 마켓에서 등록 여부를 확인하세요.") + retryHint).trim());
      report("danger", message);
      return;
    }
    const modalEl = document.getElementById("trackingModal");
    if (current()) bootstrap.Modal.getInstance(modalEl)?.hide();
    if (data.ok && data.local_ok !== true) {
      const warning = data.error || kt("마켓 등록 완료 · 주문 기록은 동기화하세요. 다시 전송하지 마세요.");
      report("warning", warning);
      return;
    }
    if (data.ok) {
      report("success", kt("운송장 저장 완료 · {courier} {no}", { courier, no: trackingNo }));
      scheduleOrderRefresh(1000);
    }
  } catch (e) {
    const message = formatOperatorGuidance(kt("운송장이 등록됐는지 확인하지 못했어요."), kt("재전송하기 전에 마켓에서 송장 등록 여부를 확인하세요."));
    report("danger", message);
  } finally {
    trackingSave = null;
    if (current() && trackingLocks.has(key) && orderModalOpen("trackingModal")) {
      saveButton.hidden = true;
      showTrackingReview("trackingModalFeedback", marketplace, orderId, document.getElementById("trackingModalFeedback").textContent);
    }
    document.getElementById("tm-courier").disabled = false;
    document.getElementById("tm-tracking-no").disabled = false;
    if (window.setButtonLoading) window.setButtonLoading(saveButton, false);
    else {
      saveButton.textContent = originalText;
      saveButton.disabled = false;
    }
  }
}

function unwrapPasteCell(raw) {
  let text = String(raw ?? "").trim();
  if (text.length >= 2 && text.startsWith('"') && text.endsWith('"')) {
    text = text.slice(1, -1).replace(/""/g, '"').trim();
  }
  const eqQuoted = text.match(/^="([\s\S]*)"$/);
  if (eqQuoted) text = eqQuoted[1].replace(/""/g, '"').trim();
  return text.replace(/^'+/, "").trim();
}

class TrackingInputError extends Error {}

function trackingInputNotice(problem) {
  if (problem instanceof TrackingInputError) return problem.message;
  return kt("운송장 번호 형식을 확인해 주세요.");
}

function cleanTrackingInput(raw) {
  // Unwrapping trims controls at the edges of quoted spreadsheet values.
  if (/[\r\n\t]/.test(raw)) {
    throw new TrackingInputError(kt("운송장 번호 형식을 확인해 주세요."));
  }
  const text = unwrapPasteCell(raw);
  if (!text) return "";
  const compact = text.replace(/\s+/g, "");
  if (/^=?[+-]?(?:\d+\.?\d*|\.\d+)e[+-]?\d+$/i.test(compact)) {
    throw new TrackingInputError(kt("운송장 번호가 지수(1.2E+11)로 깨졌어요. 엑셀에서 텍스트 형식으로 복사해 주세요."));
  }
  if (/^[=+#@-]/.test(text) || !/^[A-Za-z0-9]+(?:(?:[ \u00A0]*-[ \u00A0]*|[ \u00A0]+)[A-Za-z0-9]+)*$/.test(text)) {
    throw new TrackingInputError(kt("운송장 번호 형식을 확인해 주세요."));
  }
  const cleaned = text.replace(/[\s-]+/g, "");
  if (/^\d+e\d+$/i.test(cleaned)) {
    throw new TrackingInputError(kt("운송장 번호가 지수(1.2E+11)로 깨졌어요. 엑셀에서 텍스트 형식으로 복사해 주세요."));
  }
  return cleaned;
}

function trackingQuoteError() {
  return new TrackingInputError(kt("붙여넣은 표의 따옴표 형식이 올바르지 않아요. 표를 다시 확인해 주세요."));
}

function parseTrackingPaste(pasted) {
  let hasUnquotedTab = false;
  let inQuotes = false;
  let cur = "";
  let justClosed = false;
  for (let i = 0; i < pasted.length; i++) {
    const ch = pasted[i];
    if (inQuotes) {
      if (ch === '"') {
        if (pasted[i + 1] === '"') {
          i++;
        } else {
          inQuotes = false;
          justClosed = true;
        }
      }
      continue;
    }
    if (ch === '"') {
      if (justClosed || (cur.trim() !== "" && cur.trim() !== "=")) throw trackingQuoteError();
      inQuotes = true;
      cur += ch;
    } else if (ch === "\t") {
      hasUnquotedTab = true;
      cur = "";
      justClosed = false;
    } else if (ch === "," || ch === "\r" || ch === "\n") {
      cur = "";
      justClosed = false;
    } else if (justClosed && !/\s/.test(ch)) {
      throw trackingQuoteError();
    } else {
      cur += ch;
    }
  }
  if (inQuotes) throw trackingQuoteError();

  const delim = hasUnquotedTab ? "\t" : ",";
  const rows = [];
  let row = [];
  cur = "";
  inQuotes = false;
  justClosed = false;
  let rowHadQuotes = false;
  for (let i = 0; i < pasted.length; i++) {
    const ch = pasted[i];
    if (inQuotes) {
      if (ch === '"') {
        if (pasted[i + 1] === '"') {
          cur += '""';
          i++;
        } else {
          inQuotes = false;
          justClosed = true;
          cur += ch;
        }
      } else {
        cur += ch;
      }
      continue;
    }
    if (ch === '"') {
      if (justClosed || (cur.trim() !== "" && cur.trim() !== "=")) throw trackingQuoteError();
      inQuotes = true;
      rowHadQuotes = true;
      cur += ch;
    } else if (ch === delim) {
      row.push(cur.trim());
      cur = "";
      justClosed = false;
    } else if (ch === "\r" || ch === "\n") {
      if (ch === "\r" && pasted[i + 1] === "\n") i++;
      row.push(cur.trim());
      if (row.length > 1 || row[0] !== "" || rowHadQuotes) rows.push(row);
      row = [];
      cur = "";
      justClosed = false;
      rowHadQuotes = false;
    } else if (justClosed && !/\s/.test(ch)) {
      throw trackingQuoteError();
    } else {
      cur += ch;
    }
  }
  if (inQuotes) throw trackingQuoteError();
  row.push(cur.trim());
  if (row.length > 1 || row[0] !== "" || rowHadQuotes) rows.push(row);
  return rows;
}

function classifyTrackingHeader(cells) {
  const normHeaderCell = (cell) => unwrapPasteCell(cell).toLowerCase().replace(/[\s_\-()\[\].]+/g, "");
  const norms = cells.map(normHeaderCell);
  const isForeign = (norm) => /해외|현지|international|overseas|origin|중국|미국|일본/.test(norm);
  const orderCols = [];
  const courierCols = [];
  const trackingCols = [];
  let hasForeignTracking = false;
  const enOrderHeader = normHeaderCell(kt("주문번호"));
  norms.forEach((norm, idx) => {
    if (norm === enOrderHeader || /^(주문번호|마켓주문번호|쇼핑몰주문번호|원주문번호|orderid|orderno|ordernumber)$/.test(norm)) orderCols.push(idx);
    if (!isForeign(norm) && /^(택배사|배송사|택배사명|택배사코드|국내택배사|courier|carrier|couriercode|deliverycompany)$/.test(norm)) courierCols.push(idx);
    if (/^(운송장번호|송장번호|국내운송장|국내운송장번호|국내송장|국내송장번호|운송장|송장|trackingno|trackingnumber|invoiceno|waybill)$/.test(norm) && !isForeign(norm)) trackingCols.push(idx);
    if (isForeign(norm) && /운송장|송장|tracking|waybill/.test(norm)) hasForeignTracking = true;
  });
  if (!orderCols.length && !courierCols.length && !trackingCols.length && !hasForeignTracking) return null;
  if (orderCols.length > 1) throw new TrackingInputError(kt("주문번호 열이 여러 개예요. 필요한 열 하나만 남겨 주세요."));
  if (courierCols.length > 1) throw new TrackingInputError(kt("택배사 열이 여러 개예요. 국내 택배사 열 하나만 남겨 주세요."));
  if (trackingCols.length > 1) throw new TrackingInputError(kt("운송장 번호 열이 여러 개예요. 국내 운송장 열 하나만 남겨 주세요."));
  if (hasForeignTracking && !trackingCols.length) {
    throw new TrackingInputError(kt("국내 운송장 번호 열을 찾지 못했어요. 해외 송장이 아닌 국내 운송장 열을 확인해 주세요."));
  }
  if (orderCols.length !== 1 || trackingCols.length !== 1) {
    throw new TrackingInputError(kt("붙여넣은 표의 머리글에서 주문번호와 운송장 번호 열을 모두 확인해 주세요."));
  }
  return { orderIdx: orderCols[0], courierIdx: courierCols.length === 1 ? courierCols[0] : -1, trackingIdx: trackingCols[0], colCount: cells.length };
}

function trackingItems(orders, pasted, common, inputs) {
  const byId = new Map();
  if (!orders.length) throw new TrackingInputError(kt("주문을 먼저 선택하세요."));
  for (const order of orders) {
    if (byId.has(order.orderId)) throw new TrackingInputError(kt("주문번호가 겹쳐요. 마켓별로 나눠 선택하세요."));
    byId.set(order.orderId, order);
  }
  const commonCourier = unwrapPasteCell(common);
  const rawLines = pasted.trim() ? parseTrackingPaste(pasted) : null;
  let headerMap = null;
  let rows;
  let expectedCols = 0;
  if (rawLines) {
    headerMap = classifyTrackingHeader(rawLines[0] || []);
    rows = headerMap ? rawLines.slice(1) : rawLines;
    if (!rows.length) throw new TrackingInputError(kt("머리글 아래에 붙여넣을 주문 행이 없어요."));
    if (!headerMap) {
      expectedCols = rows[0].length;
      if (expectedCols !== 2 && expectedCols !== 3) {
        throw new TrackingInputError(kt("1행의 주문번호, 택배사, 운송장 번호를 확인하세요."));
      }
    }
  } else {
    rows = inputs.map((input) => [input.dataset.orderId, commonCourier, input.value]);
  }
  const items = rows.map((values, index) => {
    const rowNo = index + 1;
    let rawOrder, rawCourier, rawTracking;
    if (headerMap) {
      if (values.length !== headerMap.colCount) {
        throw new TrackingInputError(kt("{row}행의 열 개수가 머리글({cols}열)과 달라요. 표를 다시 확인해 주세요.", { row: rowNo, cols: headerMap.colCount }));
      }
      rawOrder = values[headerMap.orderIdx] ?? "";
      rawCourier = headerMap.courierIdx >= 0 ? (values[headerMap.courierIdx] ?? "") : commonCourier;
      rawTracking = values[headerMap.trackingIdx] ?? "";
      if (headerMap.courierIdx < 0 && !unwrapPasteCell(rawCourier)) {
        throw new TrackingInputError(kt("택배사 열이 없어요. 위 ‘공통 택배사’를 입력한 뒤 다시 확인하세요."));
      }
    } else if (rawLines && values.length !== expectedCols) {
      throw new TrackingInputError(kt("{row}행의 열 개수가 첫 행({cols}열)과 달라요. 표를 다시 확인해 주세요.", { row: rowNo, cols: expectedCols }));
    } else if (values.length === 2) {
      rawOrder = values[0];
      rawCourier = commonCourier;
      rawTracking = values[1];
      if (!rawCourier) {
        throw new TrackingInputError(kt("{row}행처럼 2열로 붙여넣으려면 위 ‘공통 택배사’를 먼저 입력해 주세요.", { row: rowNo }));
      }
    } else if (values.length === 3) {
      [rawOrder, rawCourier, rawTracking] = values;
    } else {
      throw new TrackingInputError(kt("{row}행의 주문번호, 택배사, 운송장 번호를 확인하세요.", { row: rowNo }));
    }
    const order_id = unwrapPasteCell(rawOrder);
    const courier = unwrapPasteCell(rawCourier);
    let tracking_no = "";
    try {
      tracking_no = cleanTrackingInput(rawTracking);
    } catch (err) {
      throw new TrackingInputError(kt("{row}행 · {msg}", { row: rowNo, msg: trackingInputNotice(err) }));
    }
    if (!order_id || !courier || !tracking_no) {
      throw new TrackingInputError(kt("{row}행의 주문번호, 택배사, 운송장 번호를 확인하세요.", { row: rowNo }));
    }
    const order = byId.get(order_id);
    if (!order) throw new TrackingInputError(kt("{id} 주문이 선택되지 않았거나 중복됐어요.", { id: order_id }));
    byId.delete(order_id);
    return { order_id, marketplace: order.marketplace, courier, tracking_no };
  });
  if (byId.size) throw new TrackingInputError(kt("송장 누락") + " · " + [...byId.keys()].join(", "));
  return items;
}

// Only a complete batch may advance to dispatch. The server verifies the signature again.
function hasTrackingReceipt(items) {
  const token = items[0]?.preview_token;
  if (typeof token !== "string" || !token.trim()) return false;
  // The server normalizes courier names to codes. Shopify has no store label.
  return items.every(item => item.preview_token === token &&
    typeof item.courier === "string" && item.courier.trim() &&
    typeof item.store === "string" && (item.marketplace === "shopify" || item.store.trim()));
}

// The server counts market acceptance separately from saving the local order.
function consistentTrackingRow(row) {
  if (typeof row?.ok !== "boolean") return false;
  if (["local_ok", "tracking_unknown", "tracking_not_sent"].some(
    key => key in row && typeof row[key] !== "boolean")) return false;
  if (row.tracking_unknown && row.tracking_not_sent) return false;
  if (!row.ok) return !row.local_ok;
  return !row.tracking_unknown && !row.tracking_not_sent && typeof row.local_ok === "boolean";
}

function consistentTrackingResults(data, results) {
  if (!results.every(consistentTrackingRow)) return false;
  const accepted = results.filter(row => row.ok).length;
  return data.ok === (accepted === results.length) &&
    data.success_count === accepted && data.failed_count === results.length - accepted;
}

function trackingCheckMessage() {
  return kt("송장 등록 여부를 확인하지 못했어요. 다시 보내기 전에 마켓에서 확인하세요.");
}

let trackingPreview = null;
// Reopening or editing starts a new draft, even when the values are identical.
let bulkTrackingRevision = 0;
function resetTrackingPreview() {
  bulkTrackingRevision++;
  trackingPreview = null;
  document.getElementById("bulkTrackingPreview").replaceChildren();
  document.getElementById("bulkTrackingSaveButton").textContent = kt("검증 및 미리보기");
  resetModalFeedback("bulkTrackingModalFeedback");
}
document.getElementById("bulkTrackingModal")?.addEventListener("input", resetTrackingPreview);

async function saveBulkTracking() {
  const saveButton = document.getElementById("bulkTrackingSaveButton");
  if (saveButton.disabled) return;
  const inputs = [...document.querySelectorAll("#bulkTrackingRows .bulk-tracking-no")];
  const readItems = () => trackingItems(inputs.map(input => input.dataset),
    document.getElementById("btm-paste").value, document.getElementById("btm-courier").value.trim(), inputs);
  let requested, snapshot;
  try {
    requested = readItems();
    snapshot = JSON.stringify({items: requested});
  } catch (error) {
    resetTrackingPreview();
    setModalFeedback("bulkTrackingModalFeedback", "warning", trackingInputNotice(error));
    return;
  }
  const locked = requested.find(item => trackingLocks.has(trackingKey(item.marketplace, item.order_id)));
  if (locked) {
    resetTrackingPreview();
    showTrackingReview("bulkTrackingModalFeedback", locked.marketplace, locked.order_id);
    return;
  }
  if (trackingPreview?.snapshot !== snapshot) {
    resetTrackingPreview();
    const revision = bulkTrackingRevision;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    saveButton.disabled = true;
    try {
      const response = await fetch("/seller/orders/bulk/tracking/preview", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: snapshot, signal: controller.signal
      });
      const data = await response.json();
      if (revision !== bulkTrackingRevision || JSON.stringify({items: readItems()}) !== snapshot) return;
      if (!response.ok || data.ok !== true || !Array.isArray(data.items) ||
          data.items.length !== requested.length || requested.some((row, i) =>
            row.marketplace !== data.items[i]?.marketplace || row.order_id !== data.items[i]?.order_id ||
            row.tracking_no !== data.items[i]?.tracking_no)) {
        setModalFeedback("bulkTrackingModalFeedback", "warning", data.error || kt("입력값을 확인하세요."));
        return;
      }
      if (!hasTrackingReceipt(data.items)) throw new Error("Incomplete tracking preview");
      const preview = document.getElementById("bulkTrackingPreview");
      for (const item of data.items) {
        const line = document.createElement("div");
        line.textContent = [orderMarketName(item.marketplace), item.store, item.order_id, item.courier,
                            item.tracking_no].filter(Boolean).join(" · ");
        preview.appendChild(line);
      }
      preview.scrollIntoView({block: "nearest"});
      trackingPreview = {snapshot, items: data.items};
      saveButton.textContent = kt("마켓에 송장 {count}건 전송", { count: data.items.length });
    } catch {
      if (revision !== bulkTrackingRevision) return;
      setModalFeedback("bulkTrackingModalFeedback", "warning", kt("미리보기를 불러오지 못했어요. 입력을 확인하고 다시 시도하세요."));
    } finally {
      clearTimeout(timeout);
      saveButton.disabled = false;
    }
    return;
  }
  const pasted = !!document.getElementById("btm-paste").value.trim();
  const items = trackingPreview.items;
  const keys = items.map(item => trackingKey(item.marketplace, item.order_id));
  keys.forEach(key => trackingLocks.add(key));
  resetTrackingPreview();
  saveButton.disabled = true;
  const revision = bulkTrackingRevision;
  const current = () => revision === bulkTrackingRevision;
  const notify = (message, tone = "success") => {
    const first = items[0];
    const prefix = current() ? "" : [orderMarketName(first.marketplace), first.order_id, kt("{count}건", { count: items.length }), ""].join(" · ");
    trackingToast(prefix + message, tone);
  };
  const reportError = message => {
    if (current()) setModalFeedback("bulkTrackingModalFeedback", "danger", message);
    for (const item of items) setOrderRowFeedback(item.marketplace, item.order_id, "danger", message);
    notify(message, "danger");
  };

  try {
    const resp = await fetch("/seller/orders/bulk/tracking", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items }),
    });
    const data = await parseJsonSafe(resp, "bulk tracking");
    if (!resp.ok) {
      // Older preflight rejections omit ok. Never release on mixed per-order results.
      if (data?.tracking_not_sent === true && !("results" in data) &&
          (resp.status === 400 || resp.status === 409) &&
          (data.ok === false || !("ok" in data)) && consistentTrackingRow({ok: false, ...data})) {
        keys.forEach(key => trackingLocks.delete(key));
      }
      const message = data.tracking_not_sent === true && data.error ? data.error
        : formatOperatorGuidance(data.error || kt("일괄 운송장 등록을 확인하지 못했습니다."), kt("재전송 전에 마켓에서 등록 여부를 확인하세요."));
      reportError(message);
      return;
    }
    const results = Array.isArray(data.results) ? data.results : [];
    if (!consistentTrackingResults(data, results) || results.length !== items.length || results.some((r, i) =>
      r.order_id !== items[i].order_id || r.marketplace !== items[i].marketplace)) {
      reportError(kt("결과를 모두 받지 못했습니다. 마켓에서 주문별로 확인하세요."));
      return;
    }
    results.forEach((item, index) => {
      if (!item.ok && (item.tracking_not_sent || item.tracking_unknown === false)) trackingLocks.delete(keys[index]);
      if (item.ok === true) {
        setOrderRowFeedback(item.marketplace, item.order_id, item.local_ok === true ? "success" : "warning",
          item.local_ok === true ? kt("운송장 일괄 저장 완료") : (item.error || kt("마켓 등록 완료 · 재전송하지 말고 동기화하세요.")));
        return;
      }
      if (item.tracking_unknown || item.tracking_not_sent) {
        setOrderRowFeedback(item.marketplace, item.order_id, "warning", item.error);
        return;
      }
      setOrderRowFeedback(
        item.marketplace,
        item.order_id,
        "danger",
        formatOperatorGuidance(item.error || kt("운송장 저장 실패"), kt("재전송 전 마켓에서 등록 여부를 확인하세요.")),
      );
    });
    const failedCount = results.filter((item) => item.ok !== true || item.local_ok !== true).length;
    if (current()) bootstrap.Modal.getInstance(document.getElementById("bulkTrackingModal"))?.hide();
    if (failedCount) {
      if (current()) offerUnsentTracking(requested, results, pasted);
      notify(
        results.filter(item => item.tracking_not_sent).length === failedCount
          ? kt("{count}건은 전송 전에 중단했습니다. 주문별 안내를 확인하세요.", { count: failedCount })
          : formatOperatorGuidance(kt("{count}건 확인이 필요합니다.", { count: failedCount }), kt("재전송 전 주문별 결과와 마켓을 확인하세요.")),
        "warning",
      );
    } else {
      notify(kt("일괄 운송장 등록 완료 ({count}건)", { count: items.length }));
      scheduleOrderRefresh(REFRESH_DELAY_MS, items);
    }
  } catch (error) {
    const message = formatOperatorGuidance(kt("운송장이 등록됐는지 확인하지 못했어요."), kt("재전송하기 전에 마켓에서 송장 등록 여부를 확인하세요."));
    reportError(message);
  } finally {
    saveButton.disabled = false;
  }
}

/** 토스트 알림 헬퍼 */
function showToast(message, type = "success") {
  const notice = document.getElementById("mobileOrderNotice");
  if (notice) {
    notice.textContent = message;
    return;
  }
  if (window.showGlobalToast) {
    window.showGlobalToast(message, type, { toastId: "toast", bodyId: "toast-msg" });
    return;
  }
  const toastEl = document.getElementById("toast");
  const msgEl = document.getElementById("toast-msg");
  if (!toastEl || !msgEl) return;
  msgEl.textContent = message;
  toastEl.className = `toast border-0 bg-${type === "success" ? "success" : type === "danger" ? "danger" : "warning"} text-white`;
  const toast = new bootstrap.Toast(toastEl, { delay: 3000 });
  toast.show();
}

/** URL 파라미터 기반 필터 상태 관리 */
function getFilterState() {
  const params = new URLSearchParams(window.location.search);
  return {
    marketplace: params.getAll("marketplace"),
    store: params.get("store") || "",
    status: params.get("status") || "",
    search: params.get("search") || "",
    date_from: params.get("date_from") || "",
    date_to: params.get("date_to") || "",
  };
}

function setFilterState(state) {
  const params = new URLSearchParams();
  (state.marketplace || []).forEach((mp) => params.append("marketplace", mp));
  if (state.store) params.set("store", state.store);
  if (state.status) params.set("status", state.status);
  if (state.search) params.set("search", state.search);
  if (state.date_from) params.set("date_from", state.date_from);
  if (state.date_to) params.set("date_to", state.date_to);
  window.location.search = params.toString();
}

const STATUS_TRANSITIONS = {
  new: ["paid", "canceled"],
  paid: ["preparing", "canceled", "refund_requested"],
  preparing: ["shipped", "canceled"],
  shipped: ["delivered", "returned", "exchanged"],
  delivered: ["returned", "exchanged"],
  refund_requested: ["returned", "canceled"],
};

function findOrderRow(marketplace, orderId) {
  const id = String(orderId);
  const match = Array.from(document.querySelectorAll(".order-row-chk")).find(
    (box) => box.dataset.marketplace === marketplace && String(box.dataset.orderId || box.value) === id,
  );
  if (match) return match.closest("tr");
  const rowKey = `${marketplace}::${id}`;
  return Array.from(document.querySelectorAll("tr[data-order-row]")).find(
    (row) => row.dataset.orderRow === rowKey,
  ) || null;
}

function syncOrderSourceActions(row) {
  if (!row) return;
  const status = row.querySelector(".order-row-chk")?.dataset.status || "";
  const sourced = row.querySelector("[data-sourced]")?.getAttribute("data-sourced") === "1";
  const srcLink = row.querySelector('[data-role="order-source-link"]');
  const url = srcLink && !srcLink.classList.contains("d-none") ? (srcLink.getAttribute("href") || "") : "";
  const hasUrl = Boolean(url && url !== "#");
  const singleItem = Boolean(row.querySelector(".od-product .od-item")) && !row.querySelector(".od-product .pc-badge");
  const canSourceNow = hasUrl && !sourced && singleItem && (status === "paid" || status === "preparing");
  let inlineLink = row.querySelector('[data-role="order-inline-source"]');
  const altBtn = row.querySelector('[data-role="order-source-alternative"]');
  if (!inlineLink && canSourceNow) {
    inlineLink = document.createElement("a");
    inlineLink.className = "btn btn-sm btn-ghost";
    inlineLink.dataset.role = "order-inline-source";
    inlineLink.target = "_blank";
    inlineLink.rel = "noopener";
    inlineLink.textContent = kt("소싱처에서 주문");
    (altBtn || row.querySelector(".od-tools [popovertarget]"))?.before(inlineLink);
  }
  if (inlineLink) {
    inlineLink.setAttribute("href", hasUrl ? url : "#");
    inlineLink.classList.toggle("d-none", !canSourceNow);
  }
  if (altBtn) {
    altBtn.classList.toggle("d-none", canSourceNow);
  }
}

function buildOrderStatusBadge(status) {
  const label = orderStatusName(status);
  const steps = { new: 1, paid: 2, preparing: 3, shipped: 4 };
  const badge = document.createElement("span");
  badge.dataset.st = status;
  if (Object.prototype.hasOwnProperty.call(steps, status)) {
    const n = steps[status];
    badge.className = "pc-lc pc-lc-progress";
    badge.dataset.step = String(n);
    badge.title = kt("진행 {step}/4단계", { step: n });
    const dots = document.createElement("span");
    dots.className = "pc-lc-dots";
    dots.setAttribute("aria-hidden", "true");
    for (let i = 1; i <= 4; i++) {
      const dot = document.createElement("span");
      dot.className = i <= n ? "pc-lc-dot pc-lc-dot--on" : "pc-lc-dot";
      dots.appendChild(dot);
    }
    badge.append(dots, label);
    return badge;
  }
  const icon = document.createElement("i");
  icon.setAttribute("aria-hidden", "true");
  if (status === "delivered") {
    badge.className = "pc-lc pc-lc-done";
    icon.className = "bi bi-check-circle";
    badge.append(icon, label);
  } else if (status === "canceled") {
    badge.className = "pc-lc pc-lc-cancel";
    icon.className = "bi bi-slash-circle";
    badge.append(icon, label);
  } else if (status === "returned" || status === "exchanged" || status === "refund_requested") {
    badge.className = "pc-lc pc-lc-return";
    icon.className = "bi bi-arrow-counterclockwise";
    badge.append(icon, label);
  } else {
    badge.className = "pc-lc pc-lc-cancel";
    badge.append(label);
  }
  return badge;
}

function bindStatusPromptButton(button, marketplace, orderId, status, inMenu) {
  const call = (inMenu ? "this.parentElement.hidePopover();" : "") +
    `openStatusPrompt(${JSON.stringify(marketplace)}, ${JSON.stringify(String(orderId))}, ${JSON.stringify(status)})`;
  button.onclick = null;
  button.setAttribute("onclick", call);
}

function consistentStatusReceipt(row, nextStatus) {
  if (!row || typeof row.ok !== "boolean" || row.unreadable) return false;
  if ("unchanged" in row && typeof row.unchanged !== "boolean") return false;
  if (!row.ok) return !row.unchanged;
  if ("status" in row && (typeof row.status !== "string" || row.status !== nextStatus)) return false;
  return true;
}

function applyOrderStatusInRow(marketplace, orderId, nextStatus) {
  const row = findOrderRow(marketplace, orderId);
  if (row) {
    const checkbox = row.querySelector(".order-row-chk");
    if (checkbox) checkbox.dataset.status = nextStatus;
    const currentBadge = row.querySelector(".pc-lc");
    if (currentBadge) currentBadge.replaceWith(buildOrderStatusBadge(nextStatus));
    const hasNext = Boolean((STATUS_TRANSITIONS[nextStatus] || []).length);
    row.querySelectorAll('.od-menu button[onclick*="openStatusPrompt("]').forEach((btn) => {
      if (hasNext) bindStatusPromptButton(btn, marketplace, orderId, nextStatus, true);
      else btn.remove();
    });
    const altBtn = row.querySelector('[data-role="order-source-alternative"]');
    if (!hasNext) {
      altBtn?.remove();
      row.querySelector('[data-role="order-inline-source"]')?.classList.add("d-none");
      if (!row.querySelector('[data-role="order-done"]') && !row.querySelector("[data-tracking-hold]")) {
        const done = document.createElement("small");
        done.className = "text-muted od-done";
        done.dataset.role = "order-done";
        done.textContent = kt("처리 끝난 주문");
        row.querySelector(".od-tools [popovertarget]")?.before(done);
      }
    } else if (altBtn) {
      row.querySelector('[data-role="order-done"]')?.remove();
      const canTrackInMarket = Boolean(row.querySelector('.od-menu button[onclick*="openTrackingModal("]'));
      const hasTrackingNo = Boolean(row.querySelector("td.cardcell-actions")?.previousElementSibling?.querySelector(".font-monospace"));
      const hasTrackingHold = Boolean(row.querySelector("[data-tracking-hold]"));
      const shouldTrackInline = !hasTrackingHold && canTrackInMarket && (nextStatus === "paid" || nextStatus === "preparing") && !hasTrackingNo;
      if (shouldTrackInline) {
        altBtn.textContent = kt("운송장 입력");
        altBtn.onclick = null;
        altBtn.setAttribute("onclick", `openTrackingModal(${JSON.stringify(marketplace)}, ${JSON.stringify(String(orderId))})`);
      } else {
        altBtn.textContent = kt("상태 관리");
        bindStatusPromptButton(altBtn, marketplace, orderId, nextStatus, false);
      }
    }
    syncOrderSourceActions(row);
  }
  updateBulkActionState();
}

function openStatusPrompt(marketplace, orderId, currentStatus) {
  const id = String(orderId);
  const key = orderKey(marketplace, id);
  if (statusSavingOrders.has(key)) {
    showToast(kt("이 주문의 상태 변경을 저장하고 있어요. 끝난 뒤 다시 눌러 주세요."), "warning");
    return;
  }
  const options = STATUS_TRANSITIONS[currentStatus] || [];
  if (!options.length) {
    // 안전망 — 화면은 다음 상태가 없는 주문에 이 단추를 그리지 않는다.
    showToast(kt("「{status}」 상태인 주문은 상태를 더 바꿀 수 없어요.", { status: orderStatusName(currentStatus) }), "warning");
    return;
  }
  const statusSelect = document.getElementById("sm-next-status");
  const reasonInput = document.getElementById("sm-reason");
  const helpEl = document.getElementById("sm-status-help");
  const titleEl = document.getElementById("statusModalLabel");
  const saveButton = document.getElementById("statusSaveButton");
  if (!statusSelect || !reasonInput || !helpEl) return;
  document.getElementById("sm-marketplace").value = marketplace;
  document.getElementById("sm-order-id").value = id;
  if (titleEl) {
    titleEl.textContent = kt("주문 상태 변경")
      + " · " + [orderMarketName(marketplace), id].filter(Boolean).join(" · ");
  }
  resetModalFeedback("statusModalFeedback");
  resetOrderRowFeedback(marketplace, id);
  statusSelect.disabled = false;
  reasonInput.disabled = false;
  statusSelect.innerHTML = options.map((status) => `<option value="${status}">${orderStatusChoiceName(status)}</option>`).join("");
  reasonInput.value = "";
  helpEl.textContent = kt("지금 상태: {now} · 바꿀 수 있는 상태: {list}", { now: orderStatusName(currentStatus), list: options.map(orderStatusChoiceName).join(", ") });
  if (saveButton) {
    if (statusSave) {
      saveButton.disabled = true;
      saveButton.textContent = kt("이전 주문 처리 중…");
    } else {
      saveButton.disabled = false;
      saveButton.textContent = kt("저장");
    }
  }
  const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById("statusModal"));
  modal.show();
  setTimeout(() => statusSelect.focus(), MODAL_FOCUS_DELAY_MS);
}

async function updateOrderStatus(marketplace, orderId, nextStatus, reason = "", options = {}) {
  const id = String(orderId);
  const isCurrentModal = options?.isCurrentModal || null;
  try {
    const resp = await fetch(`/seller/orders/${encodeURIComponent(marketplace)}/${encodeURIComponent(id)}/status`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ next_status: nextStatus, reason }),
    });
    const data = await parseJsonSafe(resp, "status");
    if (resp.ok && !consistentStatusReceipt(data, nextStatus)) {
      reportStatusFailure(marketplace, id, kt("저장 결과를 확인하지 못했어요. 주문 목록을 새로고침해 확인해 주세요."), isCurrentModal);
      return false;
    }
    if (!resp.ok || data.ok !== true) {
      reportStatusFailure(marketplace, id, orderFailText(resp, data, ORDER_STATUS_FAIL), isCurrentModal);
      return false;
    }
    const appliedStatus = nextStatus;
    const simulated = !data.adapter?.applied || data.adapter?.simulated;
    applyOrderStatusInRow(marketplace, id, appliedStatus);
    setOrderRowFeedback(
      marketplace,
      id,
      simulated ? "warning" : "success",
      simulated ? kt("상태 저장 완료 · {status} (고가브릿지에만 저장 · 마켓 미반영)", { status: orderStatusName(appliedStatus) }) : kt("상태 저장 완료 · {status}", { status: orderStatusName(appliedStatus) }),
    );
    const current = isCurrentModal ? isCurrentModal() : true;
    const prefix = !current && orderModalOpen("statusModal") ? `${orderMarketName(marketplace)} · ${id}: ` : "";
    showToast(
      prefix + (simulated
        ? kt("상태 저장 완료({status}) · 고가브릿지에만 저장 · 마켓 미반영", { status: orderStatusName(appliedStatus) })
        : kt("상태가 {status}(으)로 변경되었습니다.", { status: orderStatusName(appliedStatus) })),
      simulated ? "warning" : "success",
    );
    scheduleOrderRefresh(REFRESH_DELAY_MS);
    return true;
  } catch (e) {
    reportStatusFailure(marketplace, id, orderCatchText(e, ORDER_STATUS_FAIL), isCurrentModal);
    return false;
  }
}

// 같은 말을 창 안과 토스트에 두 번 띄우지 않는다 — 창이 열려 있으면 창 안에, 닫혀 있으면 토스트로 한 번.
function reportStatusFailure(marketplace, orderId, message, isCurrentModal = null) {
  const id = String(orderId);
  const current = isCurrentModal
    ? isCurrentModal()
    : (document.getElementById("sm-marketplace")?.value === marketplace && document.getElementById("sm-order-id")?.value === id);
  if (current && orderModalOpen("statusModal")) {
    setModalFeedback("statusModalFeedback", "danger", message);
    return;
  }
  setOrderRowFeedback(marketplace, id, "danger", message);
  const prefix = !current && orderModalOpen("statusModal") ? `${orderMarketName(marketplace)} · ${id}: ` : "";
  showToast(prefix + message, "danger");
}

async function submitStatusChange() {
  if (statusSave) return;
  const marketplace = document.getElementById("sm-marketplace")?.value || "";
  const orderId = String(document.getElementById("sm-order-id")?.value || "");
  const nextStatus = document.getElementById("sm-next-status")?.value || "";
  const reason = document.getElementById("sm-reason")?.value.trim() || "";
  const key = orderKey(marketplace, orderId);
  if (statusSavingOrders.has(key)) {
    setModalFeedback("statusModalFeedback", "warning", kt("이 주문의 상태 변경을 저장하고 있어요. 끝난 뒤 다시 눌러 주세요."));
    return;
  }
  if (!nextStatus) {
    const message = formatOperatorGuidance(kt("변경할 상태가 선택되지 않았습니다."), kt("다음 상태를 선택한 뒤 다시 저장하세요."));
    setModalFeedback("statusModalFeedback", "warning", message);
    showToast(message, "warning");
    return;
  }
  if (getSelectedOrders().some((o) => o.marketplace === marketplace && String(o.orderId) === orderId)) {
    pendingFailedStatusSelection = null;
    document.getElementById("selectFailedStatus")?.remove();
  }
  const saveButton = document.getElementById("statusSaveButton");
  const statusSelect = document.getElementById("sm-next-status");
  const reasonInput = document.getElementById("sm-reason");
  const current = () =>
    document.getElementById("sm-marketplace")?.value === marketplace
    && document.getElementById("sm-order-id")?.value === orderId;
  statusSave = { marketplace, orderId };
  statusSavingOrders.add(key);
  if (statusSelect) statusSelect.disabled = true;
  if (reasonInput) reasonInput.disabled = true;
  if (window.setButtonLoading && saveButton) {
    window.setButtonLoading(saveButton, true, kt("저장 중…"));
  } else if (saveButton) {
    saveButton.disabled = true;
    saveButton.textContent = kt("저장 중…");
  }
  try {
    const ok = await updateOrderStatus(marketplace, orderId, nextStatus, reason, { isCurrentModal: current });
    if (ok && current()) {
      bootstrap.Modal.getInstance(document.getElementById("statusModal"))?.hide();
    }
  } finally {
    statusSave = null;
    statusSavingOrders.delete(key);
    if (statusSelect) statusSelect.disabled = false;
    if (reasonInput) reasonInput.disabled = false;
    if (window.setButtonLoading && saveButton) {
      window.setButtonLoading(saveButton, false);
    }
    if (saveButton) {
      saveButton.disabled = false;
      saveButton.textContent = kt("저장");
    }
  }
}

function renderFailedStatusSelectionButton(hintEl) {
  if (!hintEl || !pendingFailedStatusSelection) return;
  const { selection, failedKeys, count } = pendingFailedStatusSelection;
  if (orderSelectionKey(getSelectedOrders()) !== selection) {
    pendingFailedStatusSelection = null;
    return;
  }
  const button = document.createElement("button");
  button.type = "button";
  button.id = "selectFailedStatus";
  button.className = "btn btn-primary btn-sm";
  button.textContent = kt("실패 {count}건만 선택", { count });
  button.onclick = () => {
    if (!button.isConnected || !pendingFailedStatusSelection || orderSelectionKey(getSelectedOrders()) !== selection) {
      pendingFailedStatusSelection = null;
      button.remove();
      return;
    }
    pendingFailedStatusSelection = null;
    for (const box of getSelectedOrderCheckboxes()) {
      box.checked = failedKeys.has(orderKey(box.dataset.marketplace, String(box.dataset.orderId || box.value)));
    }
    updateBulkActionState();
  };
  hintEl.prepend(button, " ");
}

function offerFailedStatusSelection(requested, results) {
  const failed = results.filter((item) => !item.ok);
  if (!failed.length || failed.length === results.length) {
    pendingFailedStatusSelection = null;
    return;
  }
  const selection = orderSelectionKey(requested);
  if (orderSelectionKey(getSelectedOrders()) !== selection) {
    pendingFailedStatusSelection = null;
    return;
  }
  pendingFailedStatusSelection = {
    selection,
    failedKeys: new Set(failed.map((item) => orderKey(item.marketplace, String(item.order_id)))),
    count: failed.length,
  };
  updateBulkActionState();
}

function openBulkStatusModal() {
  pendingFailedStatusSelection = null;
  document.getElementById("selectFailedStatus")?.remove();
  const selectedOrders = getSelectedOrders();
  const allowedStatuses = getAllowedStatusesForSelection(selectedOrders);
  if (!selectedOrders.length) {
    showToast(formatOperatorGuidance(kt("선택된 주문이 없습니다."), kt("주문을 1건 이상 선택한 뒤 다시 시도하세요.")), "warning");
    return;
  }
  if (!allowedStatuses.length) {
    showToast(
      formatOperatorGuidance(kt("공통으로 적용할 수 있는 다음 상태가 없습니다."), kt("같은 상태 흐름을 공유하는 주문만 함께 선택하세요.")),
      "warning",
    );
    return;
  }

  const select = document.getElementById("bsm-next-status");
  const reason = document.getElementById("bsm-reason");
  const helpEl = document.getElementById("bsm-status-help");
  const summaryEl = document.getElementById("bulkStatusSelectionSummary");
  if (!select || !reason || !helpEl || !summaryEl) return;

  bulkStatusRevision += 1;
  resetModalFeedback("bulkStatusModalFeedback");
  select.innerHTML = allowedStatuses.map((status) => `<option value="${status}">${orderStatusChoiceName(status)}</option>`).join("");
  reason.value = "";
  summaryEl.textContent = kt("{count}건 선택 · 공통으로 가능한 상태만 표시합니다.", { count: selectedOrders.length });
  helpEl.textContent = kt("바꿀 수 있는 상태: {list}", { list: allowedStatuses.map(orderStatusChoiceName).join(", ") });

  const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById("bulkStatusModal"));
  modal.show();
  setTimeout(() => select.focus(), MODAL_FOCUS_DELAY_MS);
}

function requestBulkStatusChange(nextStatus, reason = "") {
  if (bulkStatusSaving) {
    showToast(kt("{target}: 상태 변경을 저장하고 있어요. 끝난 뒤 다시 눌러 주세요.", { target: bulkStatusSaving }), "warning");
    return;
  }
  const orders = getSelectedOrders();
  if (!orders.length) {
    showToast(formatOperatorGuidance(kt("선택된 주문이 없습니다."), kt("주문을 다시 선택한 뒤 재시도하세요.")), "warning");
    return;
  }
  const savingOne = orders.find((o) => statusSavingOrders.has(orderKey(o.marketplace, String(o.orderId))));
  if (savingOne) {
    showToast(kt("{target}: 상태 변경을 저장하고 있어요. 끝난 뒤 다시 눌러 주세요.", { target: `${orderMarketName(savingOne.marketplace)} · ${savingOne.orderId}` }), "warning");
    return;
  }
  pendingFailedStatusSelection = null;
  resetModalFeedback("bulkStatusModalFeedback");
  openBulkActionConfirm({
    title: kt("선택 주문 일괄 상태 변경"),
    summary: kt("대상 {count}건을 {status}(으)로 변경합니다.", { count: orders.length, status: orderStatusName(nextStatus) }),
    impact: kt("고가브릿지에만 저장됩니다. 실제 발송·취소는 마켓에서 처리하세요. 동기화하면 마켓 상태로 바뀔 수 있습니다."),
    confirmText: kt("내 기록에 저장"),
    onConfirm: () => {
      if (orderSelectionKey(getSelectedOrders()) !== orderSelectionKey(orders)) {
        showToast(kt("{target}: 확인하는 사이 선택이 달라져 저장하지 않았어요. 선택을 확인하고 다시 눌러 주세요.", { target: orderTargetName(orders) }), "warning");
        return false;
      }
      return saveBulkStatusChange(orders, nextStatus, reason);
    },
  });
}

/** 확인한 주문만 저장한다. 답이 늦게 와도 그사이 새로 고른 주문의 창과 입력은 건드리지 않는다. */
async function saveBulkStatusChange(orders, nextStatus, reason) {
  if (bulkStatusSaving) return false;
  const keys = orders.map((o) => orderKey(o.marketplace, String(o.orderId)));
  if (keys.some((k) => statusSavingOrders.has(k))) {
    showToast(kt("상태 변경을 저장 중인 주문이 포함되어 있어요. 끝난 뒤 다시 눌러 주세요."), "warning");
    return false;
  }
  pendingFailedStatusSelection = null;
  document.getElementById("selectFailedStatus")?.remove();
  const revision = bulkStatusRevision;
  const target = orderTargetName(orders);
  bulkStatusSaving = target;
  keys.forEach((k) => statusSavingOrders.add(k));
  const isCurrent = () => revision === bulkStatusRevision && orderSelectionKey(getSelectedOrders()) === orderSelectionKey(orders);
  const fail = (message) => {
    // 창이 열려 있으면 창 안에 한 번, 닫혔으면 토스트로 한 번.
    if (isCurrent() && orderModalOpen("bulkStatusModal")) setModalFeedback("bulkStatusModalFeedback", "danger", message);
    else showToast(`${target}: ${message}`, "danger");
    return false;
  };
  const saveButton = document.getElementById("bulkStatusSaveButton");
  if (window.setButtonLoading && saveButton) {
    window.setButtonLoading(saveButton, true, kt("저장 중…"));
  } else if (saveButton) {
    saveButton.disabled = true;
  }

  try {
    const resp = await fetch("/seller/orders/bulk/status", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        items: orders.map((order) => ({ order_id: order.orderId, marketplace: order.marketplace })),
        next_status: nextStatus,
        reason,
      }),
    });
    const data = await parseJsonSafe(resp, "bulk status");
    if (!resp.ok) {
      return fail(orderFailText(resp, data, ORDER_STATUS_FAIL));
    }
    const results = Array.isArray(data?.results) ? data.results : [];
    const unknown = () => fail(formatOperatorGuidance(kt("저장 결과를 확인하지 못했습니다."), kt("주문 목록을 새로고침해 상태를 확인하세요.")));
    if (results.length !== orders.length || !results.every((item) => consistentStatusReceipt(item, nextStatus))) return unknown();
    const answered = results.map(item => ({ marketplace: item.marketplace, orderId: item.order_id }));
    const failedCount = results.filter(item => !item.ok).length;
    if (orderSelectionKey(answered) !== orderSelectionKey(orders)
        || data.ok !== (failedCount === 0) || data.failed_count !== failedCount
        || data.success_count !== results.length - failedCount) return unknown();
    const wasCurrent = isCurrent();
    results.forEach((item) => {
      if (item.ok) {
        applyOrderStatusInRow(item.marketplace, String(item.order_id), nextStatus);
        setOrderRowFeedback(
          item.marketplace,
          item.order_id,
          "warning",
          item.unchanged ? kt("상태 유지") : kt("고가브릿지에만 저장 · 마켓에는 반영되지 않음"),
        );
        return;
      }
      const action = Array.isArray(item.allowed) && item.allowed.length
        ? kt("허용 상태({list}) 중 하나를 선택한 뒤 다시 시도하세요.", { list: item.allowed.map(orderStatusName).join(", ") })
        : kt("현재 주문 상태와 마켓 권한을 확인한 뒤 다시 시도하세요.");
      setOrderRowFeedback(item.marketplace, item.order_id, "danger", formatOperatorGuidance(item.error || kt("상태 변경 실패"), action));
    });
    if (wasCurrent) bootstrap.Modal.getInstance(document.getElementById("bulkStatusModal"))?.hide();
    if (failedCount) {
      if (wasCurrent) offerFailedStatusSelection(orders, results);
      showToast(
        target + ": " + formatOperatorGuidance(kt("{count}건 상태 변경에 실패했습니다.", { count: failedCount }), kt("주문마다 표시된 안내를 확인한 뒤 다시 시도하세요.")),
        "warning",
      );
    } else {
      showToast(kt("{target}: {count}건 처리 · 마켓 상태는 바뀌지 않았습니다.", { target, count: results.length }), "warning");
      scheduleOrderRefresh(REFRESH_DELAY_MS, results);
    }
    return true;
  } catch (error) {
    return fail(orderCatchText(error, ORDER_STATUS_FAIL));
  } finally {
    keys.forEach((k) => statusSavingOrders.delete(k));
    bulkStatusSaving = "";
    if (window.setButtonLoading && saveButton) {
      window.setButtonLoading(saveButton, false);
    } else if (saveButton) {
      saveButton.disabled = false;
    }
  }
}

function submitBulkStatusChange() {
  const nextStatus = document.getElementById("bsm-next-status")?.value || "";
  const reason = document.getElementById("bsm-reason")?.value.trim() || "";
  if (!nextStatus) {
    const message = formatOperatorGuidance(kt("변경할 상태가 선택되지 않았습니다."), kt("다음 상태를 선택한 뒤 다시 시도하세요."));
    setModalFeedback("bulkStatusModalFeedback", "warning", message);
    showToast(message, "warning");
    return;
  }
  requestBulkStatusChange(nextStatus, reason);
}

function bulkUpdateSelectedStatus(nextStatus) {
  const allowedStatuses = getAllowedStatusesForSelection(getSelectedOrders());
  if (!allowedStatuses.includes(nextStatus)) {
    showToast(
      formatOperatorGuidance(kt("선택한 주문에 공통으로 적용할 수 없는 상태입니다."), kt("같은 상태 흐름을 공유하는 주문만 선택한 뒤 다시 시도하세요.")),
      "warning",
    );
    return;
  }
  requestBulkStatusChange(nextStatus);
}

initCourierTypeahead();
initOrderSelection();
document.getElementById("tm-tracking-no")?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    document.getElementById("trackingSaveButton")?.focus();
  }
});

// v56 STEP2: 주문 정보 복사(소싱처 주문서 붙여넣기용) — 옵션·수량·수취인 메모.
function _kgpCopyText(text, okMsg) {
  function ok() { try { (window.pcToast || function (m) { alert(m); })(okMsg, 'success'); } catch (e) {} }
  function fail() { try { (window.pcToast || function (m) { alert(m); })(kt('복사 실패 — 길게 눌러 직접 복사하세요.'), 'warning'); } catch (e) {} }
  function fallback() {
    var ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select();
    try { if (document.execCommand('copy')) ok(); else fail(); } catch (e) { fail(); } ta.remove();
  }
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(ok, fallback);
    } else {
      fallback();
    }
  } catch (e) { fail(); }
}

function kgpCopyOrder(btn) {
  _kgpCopyText(btn.getAttribute('data-copy-order') || '', kt('주문 정보를 복사했어요. 소싱처 주문서에 붙여넣으세요.'));
}

function kgpCopyOrderId(btn) {
  var id = btn.getAttribute('data-copy-id') || '';
  if (!id) return;
  _kgpCopyText(id, kt('주문번호를 복사했어요.'));
}

// v56 STEP2: '소싱 주문 완료' 토글 — 서버 notes 마커 영속(무엇을 시켰는지 추적).
async function kgpToggleSourced(btn, marketplace, orderId) {
  if (!btn || btn.disabled) return;
  const notify = (msg, tone) => { try { (window.pcToast || showToast)(msg, tone); } catch (_) {} };
  const failMsg = kt("소싱 완료 상태를 바꾸지 못했어요. 잠시 후 다시 눌러 주세요.");
  btn.disabled = true;
  try {
    const resp = await fetch('/seller/orders/' + encodeURIComponent(marketplace) + '/' + encodeURIComponent(orderId) + '/sourced', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: '{}'
    });
    const data = await parseJsonSafe(resp, "sourcing");
    if (resp.ok && (data?.ok !== true || typeof data.sourced !== "boolean" || data.unreadable)) {
      notify(kt("소싱 완료 상태를 확인하지 못했어요. 새로고침해 확인해 주세요."), "danger");
      return;
    }
    if (!resp.ok || data?.ok !== true) {
      notify(orderFailText(resp, data, failMsg), "danger");
      return;
    }
    const span = btn.querySelector('span');
    btn.classList.toggle('is-done', data.sourced);
    btn.classList.remove('btn-success', 'btn-outline-success');
    btn.setAttribute('data-sourced', data.sourced ? '1' : '0');
    if (span) {
      span.textContent = data.sourced ? kt("소싱 주문 완료") : kt("소싱 주문 완료로 표시");
    }
    syncOrderSourceActions(btn.closest("tr"));
    notify(
      data.sourced ? kt("소싱 주문 완료로 표시했어요.") : kt("소싱 완료 표시를 해제했어요."),
      "success",
    );
  } catch (err) {
    notify(orderCatchText(err, failMsg), "danger");
  } finally {
    btn.disabled = false;
  }
}

function editOrderCost(button) {
  const dialog = document.getElementById("order-cost-dialog");
  const form = dialog.querySelector("form");
  const error = form.querySelector("[role=alert]");
  button.closest("[popover]").hidePopover();
  dialog.querySelector("#order-cost-id").textContent = button.closest("tr").querySelector(".order-row-chk").value;
  form.elements.url.value = button.dataset.source;
  form.elements.cost.value = button.dataset.cost;
  error.textContent = "";
  form.onsubmit = async function saveCost(event) {
    event.preventDefault();
    const submit = form.querySelector("[type=submit]");
    if (submit.disabled) return;
    const {url, cost} = form.elements;
    // 12-31 걸어보기 5: 브라우저 말풍선(영어) 대신 이 대화상자 안에 우리말로 — 앞머리(https://) 없이 붙여도 받는다.
    let address = url.value.trim();
    if (address && !/^[a-z][a-z0-9+.-]*:\/\//i.test(address)) address = "https://" + address;
    if (address) {
      let ok = false;
      try {
        const parsed = new URL(address);
        ok = /^https?:$/.test(parsed.protocol) && parsed.hostname.includes(".") && !parsed.username && !/\s/.test(address);
      } catch (_) { ok = false; }
      if (!ok) { error.textContent = kt("주소는 쇼핑몰 상품 페이지를 그대로 붙여 넣어 주세요"); url.focus(); return; }
    }
    const amount = cost.value.trim();
    if ((!amount && cost.validity && cost.validity.badInput) || (amount && !(/^\d{1,12}$/.test(amount) && Number(amount) >= 1))) {
      error.textContent = kt("원가는 1원 이상으로 적어 주세요"); cost.focus(); return;
    }
    if (amount && Number(amount) > 100000000) { error.textContent = kt("원가가 너무 커요. 숫자를 확인해 주세요."); cost.focus(); return; }
    error.textContent = "";
    url.value = address;
    const saved = {url: address, cost: amount};
    submit.disabled = true;
    try {
      const response = await fetch(button.dataset.endpoint, {
        method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify(saved)
      });
      const data = await parseJsonSafe(response, "cost");
      if (response.ok && data?.ok === true && !data.unreadable) {
        button.dataset.source = saved.url;
        button.dataset.cost = saved.cost;
        // 12-31 걸어보기 6: 적은 원가·구매 주소를 그 줄에 바로 반영한다(새로고침을 기다리지 않는다).
        const row = button.closest("tr");
        const costLine = row?.querySelector('[data-role="order-cost"]');
        if (costLine) {
          costLine.textContent = saved.cost ? kt("원가 {amount}", { amount: kt("{amount}원", { amount: Number(saved.cost).toLocaleString("ko-KR") }) }) : "";
          costLine.classList.toggle("d-none", !saved.cost);
        }
        const menu = button.closest(".od-menu");
        const fallbackUrl = saved.url || button.dataset.initialSource || "";
        if (menu) {
          const srcLink = menu.querySelector('[data-role="order-source-link"]');
          const srcEmpty = menu.querySelector('[data-role="order-source-empty"]');
          if (fallbackUrl) {
            if (srcLink) { srcLink.setAttribute("href", fallbackUrl); srcLink.classList.remove("d-none"); }
            if (srcEmpty) srcEmpty.classList.add("d-none");
          } else if (srcLink) {
            srcLink.setAttribute("href", "#"); srcLink.classList.add("d-none");
            if (srcEmpty) srcEmpty.classList.remove("d-none");
          }
        }
        syncOrderSourceActions(row);
        if (form.onsubmit === saveCost && saved.url === url.value.trim() && saved.cost === cost.value.trim()) {
          dialog.close();
          (window.pcToast || function(){})(kt('저장했어요 — 순이익은 장부·정산에서 볼 수 있어요'), 'success');
        }

      } else if (form.onsubmit === saveCost) {
        error.textContent = response.ok
          ? kt("저장 여부를 확인하지 못했습니다. 새로고침해 확인하세요.")
          : orderFailText(response, data, kt("저장하지 못했습니다."));
      }
    } catch (_) {
      if (form.onsubmit === saveCost) error.textContent = kt("저장 여부를 확인하지 못했습니다. 새로고침해 확인하세요.");
    } finally {
      submit.disabled = false;
    }
  };
  dialog.showModal();
}


function initMobileTracking() {
  const sheet = document.getElementById("mobileTracking");
  if (!sheet) return;
  const form = sheet.querySelector("form");
  const choices = form.elements.courier;
  const submit = form.querySelector("[type=submit]");
  const notice = form.querySelector("[role=status]");
  let current;
  function showReviewLink(keepDraft = false) {
    const order = current.closest(".m-card")?.querySelector('[data-role="m-order"]');
    if (!order) return;
    const link = document.createElement("a");
    link.href = order.href;
    link.className = "btn btn-ghost w-100 mt-2";
    link.dataset.trackingReview = "";
    link.textContent = kt("이 주문의 송장 상태 확인 →");
    current.after(link);
    if (keepDraft) {
      notice.append(link.cloneNode(true));
      return;
    }
    // Keep the new action above the fixed mobile tab bar.
    link.scrollIntoView({block: "center"});
  }
  for (const button of document.querySelectorAll("[data-mobile-track]")) {
    button.addEventListener("click", () => {
      if (submit.disabled) return;
      current = button;
      submit.hidden = false;
      form.reset();
      sheet.querySelector("#mobileTrackingOrder").textContent = button.dataset.label;
      notice.textContent = "";
      choices.replaceChildren(new Option(kt("택배사를 선택하세요"), ""));
      const market = button.dataset.mobileTrack;
      COURIER_CATALOG.forEach(row => {
        const code = market === "smartstore" ? row.naver_code :
          market === "coupang" ? row.coupang_code :
          market === "shopify" ? row.shopify_name || row.name : row.name;
        const disabled = !code || (market === "coupang" && !row.coupang_status?.selectable);
        const option = new Option(row.name + (disabled ? " · " + kt("발송 코드 미지원") : ""), code || "");
        option.disabled = disabled;
        choices.add(option);
      });
      sheet.showModal();
    });
  }
  sheet.addEventListener("cancel", event => { if (submit.disabled) event.preventDefault(); });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const number = form.elements.tracking_no;
    let tracking_no = "";
    try {
      tracking_no = cleanTrackingInput(number.value);
      number.value = tracking_no;
    } catch (err) {
      notice.textContent = trackingInputNotice(err);
      return;
    }
    const courier = choices.value;
    if (submit.disabled || !current || current.disabled || !tracking_no || !courier) return;
    choices.disabled = number.disabled = true;
    sheet.setAttribute("closedby", "none");
    submit.disabled = true;
    const close = form.querySelector("[type=button]");
    close.disabled = true;
    notice.textContent = kt("마켓에서 등록 결과를 확인하고 있어요.");
    try {
      const response = await fetch(current.dataset.endpoint, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({courier, tracking_no})
      });
      const result = await response.json();
      const valid = consistentTrackingRow(result) && (!result.ok || response.ok);
      if (!valid || result.tracking_unknown) {
        current.disabled = true;
        current.textContent = kt("송장 확인 필요");
        sheet.close();
        showReviewLink();
        showToast((valid && result.error) || trackingCheckMessage(), "warning");
        return;
      }
      if (!response.ok || result.ok !== true) {
        notice.textContent = result.error || kt("송장 등록을 확인하지 못했어요. 마켓에서 확인해 주세요.");
        return;
      }
      current.disabled = true;
      current.textContent = kt("마켓 송장 등록 완료");
      sheet.close();
      if (result.local_ok === true) {
        showToast(kt("송장을 등록했어요."));
        scheduleOrderRefresh(REFRESH_DELAY_MS);
      } else {
        showReviewLink();
        showToast(result.error || kt("마켓에 등록됐지만 주문 기록을 저장하지 못했어요. 다시 보내지 말고 동기화하세요."), "warning");
      }
    } catch {
      // The marketplace may have accepted the shipment even if the reply was lost.
      if (current.disabled) return;
      current.disabled = true;
      current.textContent = kt("송장 확인 필요");
      submit.hidden = true;
      notice.textContent = kt("응답을 받지 못했어요. 다시 보내기 전에 마켓에서 확인하세요.");
      showReviewLink(true);
    } finally {
      submit.disabled = false;
      close.disabled = false;
      choices.disabled = number.disabled = false;
      sheet.removeAttribute("closedby");
      if ((!current.disabled || submit.hidden) && !sheet.open) sheet.showModal();
    }
  });
}
initMobileTracking();

document.querySelectorAll("[data-tracking-recheck]").forEach(button => {
  button.addEventListener("click", async () => {
    if (button.disabled) return;
    const note = button.nextElementSibling;
    button.disabled = true;
    note.textContent = kt("마켓에서 등록 여부를 확인하고 있습니다.");
    try {
      const response = await fetch(button.dataset.trackingRecheck, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"
      });
      const data = await response.json();
      if (response.ok && data.ok === true) {
        note.textContent = data.message;
        button.textContent = kt("조회 완료");
        button.dataset.recheckDone = "1";
        scheduleOrderRefresh(REFRESH_DELAY_MS);
        return;
      }
      note.textContent = data.error || kt("주문을 확인하지 못했습니다.");
    } catch {
      note.textContent = kt("조회 결과를 받지 못했습니다. 주문 목록을 새로고침하세요.");
    }
    button.disabled = false;
  });
});


// This panel only reads Coupang. Keep the last successful response per period and store in memory.
function setupPendingScan(button) {
  const retry = document.getElementById("pendingRetry");
  const progress = document.getElementById("pendingProgress");
  const errors = document.getElementById("pendingErrors");
  const list = document.getElementById("pendingRows");
  const tools = document.getElementById("pendingTools");
  const search = document.getElementById("pendingSearch");
  const reviewOnly = document.getElementById("pendingReview");
  const count = document.getElementById("pendingCount");
  const ageButtons = document.querySelectorAll("#pendingAge [data-days]");
  const clear = document.getElementById("pendingClear");
  let minDays = 0;

  // Both dates are KST calendar labels. Compare at UTC midnight to avoid device timezone and DST.
  function dayNumber(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) throw Error();
    const ms = Date.parse(value + "T00:00:00Z");
    if (!Number.isFinite(ms) || new Date(ms).toISOString().slice(0, 10) !== value) throw Error();
    return ms / 86400000;
  }
  const periods = [0, 1, 2, 3];
  const results = new Map();
  const gaps = new Map();
  let anchor;
  let rows = [];

  function renderRows() {
    const query = search.value.trim().toLowerCase();
    const matches = rows.filter(row => (!reviewOnly.checked || row.review) &&
      [row.id, row.title, row.store].some(value => value.toLowerCase().includes(query)));
    for (const option of ageButtons) {
      const days = Number(option.dataset.days);
      const active = days === minDays;
      option.setAttribute("aria-pressed", String(active));
      option.classList.toggle("btn-primary", active);
      option.classList.toggle("btn-outline-secondary", !active);
      option.querySelector("span").textContent = kt("{count}건", { count: matches.filter(row => row.age >= days).length });
    }
    clear.hidden = !query && !reviewOnly.checked && !minDays;
    const filtered = matches.filter(row => row.age >= minDays);
    const fragment = document.createDocumentFragment();
    for (const row of filtered) {
      const item = document.createElement("li");
      item.className = "border-top mt-2 pt-2 small text-break";
      const title = document.createElement("strong");
      title.textContent = row.quantity ? row.title + " · " + kt("총 {count}개", { count: row.quantity }) : row.title + " · " + kt("쿠팡 윙에서 상자별 확인");
      const meta = document.createElement("div");
      meta.className = row.review ? "text-danger fw-semibold" : "text-muted";
      meta.textContent = [row.date, row.store, row.id, row.status].join(" · ") + (row.stale ? " · " + kt("이전 조회 결과") : "");
      const age = document.createElement("span");
      age.className = "badge rounded-pill me-2 bg-secondary";
      age.textContent = row.age ? kt("주문 후 {days}일", { days: row.age }) : kt("당일 주문");
      item.append(age, title, meta);
      fragment.append(item);
    }
    list.replaceChildren(fragment);
    tools.hidden = rows.length === 0;
    count.textContent = filtered.length ? kt("{shown} / {total}건 표시", { shown: filtered.length, total: rows.length }) : kt("조건에 맞는 주문이 없습니다");
  }

  function render(message) {
    rows = [...results.values()].flat().sort((a, b) => a.date.localeCompare(b.date));
    const review = rows.filter(row => row.review).length;
    const prefix = [anchor && kt("{date} 기준", { date: anchor }), message || (gaps.size && kt("조회 미완료"))].filter(Boolean).join(" · ");
    const stale = rows.filter(row => row.stale).length;
    progress.textContent = [prefix, kt("목록 {count}건", { count: rows.length }), kt("확인 필요 {count}건", { count: review })].join(" · ")
      + (stale ? " · " + kt("이전 결과 {count}건 포함", { count: stale }) : "");
    errors.replaceChildren();
    for (const gap of gaps.values()) {
      const line = document.createElement("div");
      line.textContent = gap;
      errors.append(line);
    }
    renderRows();
  }

  function remember(index, data) {
    const {failed, stores, unchecked = []} = data;
    const hasStore = name => Object.prototype.hasOwnProperty.call(stores, name);
    if (!data.anchor || !data.first || !data.last || (anchor && data.anchor !== anchor)
        || typeof data.anchor !== "string" || !Array.isArray(failed) || !Array.isArray(unchecked) || !stores
        || data.ok !== (!failed.length && !unchecked.length)
        || Object.keys(stores).length + failed.length !== 2
        || new Set([...Object.keys(stores), ...failed]).size !== 2
        || failed.some(hasStore)
        || unchecked.some(name => !hasStore(name))) throw Error();
    const asOf = dayNumber(data.anchor);
    const batch = Object.entries(stores).flatMap(([store, orders]) =>
      orders.map(order => {
        if (![order.id, order.title, order.date, order.status].every(v => typeof v === "string")) throw Error();
        const age = asOf - dayNumber(order.date);
        if (age < 0 || age >= 112) throw Error();
        return {...order, store, age};
      }));
    anchor = data.anchor;
    const previous = (results.get(index) || []).filter(row => failed.includes(row.store));
    results.set(index, batch.concat(previous.map(row => ({...row, stale: true, review: true}))));
    const issues = [];
    if (failed.length) issues.push(kt("{names} 조회 실패", { names: failed.join(", ") }));
    if (unchecked.length) issues.push(kt("{names} 출고 이력 미확인. 쿠팡 윙에서 분리배송 여부를 확인하세요.", { names: unchecked.join(", ") }));
    if (issues.length) gaps.set(index, `${data.first} ~ ${data.last} · ${issues.join(" / ")}`);
    else gaps.delete(index);
  }

  function reset() {
    results.clear();
    gaps.clear();
    anchor = undefined;
    resetFilters();
  }

  function resetFilters() {
    minDays = 0;
    search.value = "";
    reviewOnly.checked = false;
    list.scrollTop = 0;
  }

  async function run(indices) {
    if (button.disabled) return;
    button.disabled = true;
    retry.hidden = true;
    try {
      for (const [step, index] of indices.entries()) {
        render(kt("쿠팡 조회 중 · {step}/{total} 구간", { step: step + 1, total: indices.length }));
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 120000);
        try {
          const response = await fetch("/seller/orders/coupang-pending", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({index, anchor}), signal: controller.signal
          });
          if ([401, 403].includes(response.status) || response.redirected) {
            reset();
            render(kt("로그인과 주문 조회 권한을 확인하세요."));
            return;
          }
          if (response.status === 400 && anchor) {
            reset();
            render(kt("기준일이 만료됐습니다. 전체를 다시 조회하세요."));
            return;
          }
          if (!response.ok) throw Error();
          remember(index, await response.json());
        } catch {
          const old = results.get(index) || [];
          results.set(index, old.map(row => ({...row, stale: true, review: true})));
          gaps.set(index, kt("최근 {first}~{last}일 구간 조회 실패", { first: index * 28 + 1, last: (index + 1) * 28 }));
          if (!anchor) {
            render(kt("기준일을 확인하지 못했습니다. 전체를 다시 조회하세요."));
            return;
          }
        } finally {
          clearTimeout(timeout);
        }
      }
      render();
      retry.hidden = !gaps.size;
      retry.textContent = kt("미완료 {count}구간 다시 조회", { count: gaps.size });
    } finally {
      button.disabled = false;
    }
  }

  button.addEventListener("click", () => {
    if (button.disabled) return;
    reset();
    run(periods);
  });
  retry.addEventListener("click", () => run([...gaps.keys()]));
  function applyFilters() {
    list.scrollTop = 0;
    renderRows();
  }
  for (const option of ageButtons) {
    option.addEventListener("click", () => {
      minDays = Number(option.dataset.days);
      applyFilters();
    });
  }
  clear.addEventListener("click", () => {
    resetFilters();
    renderRows();
    search.focus();
  });
  search.addEventListener("input", applyFilters);
  reviewOnly.addEventListener("change", applyFilters);
}

const pendingScanButton = document.getElementById("pendingScan");
if (pendingScanButton) setupPendingScan(pendingScanButton);
