const supportChat = document.querySelector("#support-chat");
if (supportChat && typeof supportChat.showModal === "function") {
  const panel = supportChat.querySelector(".support-chat-body");
  const history = supportChat.querySelector("[data-chat-history]");
  const compose = supportChat.querySelector(".support-chat-compose");
  const bot = supportChat.querySelector("[data-chat-bot]");
  const status = supportChat.querySelector("[data-chat-status]");
  const guest = supportChat.querySelector("[data-chat-guest]");
  const notice = document.querySelector("[data-support-notice]");
  let dismissNotice;
  if (notice) {
    const steps = [...notice.querySelectorAll("[data-support-notice-step]")];
    const message = notice.querySelector("[data-support-notice-message]");
    const sessionKey = "support-notice-next";
    let nextStep = 0;
    try {
      nextStep = Number(sessionStorage.getItem(sessionKey)) || 0;
    } catch { /* Storage is optional in private browsing. */ }
    let noticeTimer;

    dismissNotice = () => {
      clearTimeout(noticeTimer);
      notice.hidden = true;
    };
    const showNotice = () => {
      if (supportChat.open || !steps[nextStep]) return;
      notice.hidden = false;
      message.textContent = steps[nextStep].content.textContent.trim();
      nextStep += 1;
      try {
        sessionStorage.setItem(sessionKey, String(nextStep));
      } catch { /* Keep the current page usable without storage. */ }
      noticeTimer = setTimeout(advanceNotice, 10000);
    };
    const advanceNotice = () => {
      dismissNotice();
      if (steps[nextStep]) noticeTimer = setTimeout(showNotice, 2200);
    };
    notice.querySelector("[data-dismiss-support-notice]").addEventListener("click", advanceNotice);
    supportChat.addEventListener("close", () => {
      if (steps[nextStep]) noticeTimer = setTimeout(showNotice, 2200);
    });
    if (steps[nextStep]) noticeTimer = setTimeout(showNotice, 3500);
  }
  let opener;
  let refreshTimer;
  let readingHistory = false;
  let historyVersion;
  const topicReplies = {
    "استعلام کتاب": "نام کتاب و در صورت امکان نام نویسنده یا شابک را بفرستید.",
    "سبد خرید و پرداخت": "بگویید در کدام مرحله از خرید یا پرداخت به مشکل خوردید.",
    "سفارش و ارسال": "کد سفارش و پرسش‌تان دربارهٔ ارسال را بفرستید.",
    "حساب و سایر پرسش‌ها": "پرسش‌تان را بنویسید تا به همکاران پشتیبانی برسد.",
  };
  const makeBubble = (text, customer = false) => {
    const bubble = document.createElement("p");
    bubble.className = customer ? "chat-bubble chat-bubble-user" : "chat-bubble";
    bubble.textContent = text;
    return bubble;
  };
  const refreshHistory = async () => {
    if (!history || readingHistory || document.hidden || !supportChat.open) return;
    readingHistory = true;
    try {
      const response = await fetch(supportChat.dataset.endpoint, {headers: {Accept: "application/json"}});
      if (!response.ok || response.redirected) throw new Error();
      const {conversations} = await response.json();
      const version = JSON.stringify(conversations);
      if (version === historyVersion) return;
      historyVersion = version;
      history.replaceChildren();
      for (const thread of conversations.reverse()) {
        const heading = document.createElement("h3");
        const link = document.createElement("a");
        link.href = thread.url;
        link.textContent = `${thread.subject} · پیام شمارهٔ ${thread.id.toLocaleString("fa-IR", {useGrouping: false})}`;
        heading.append(link);
        history.append(heading, makeBubble(thread.message, true));
        if (thread.reply) history.append(makeBubble(`پشتیبانی: ${thread.reply}`));
        else if (!thread.closed) history.append(makeBubble("ربات: پیام ثبت شد. همکاران ما در اولین فرصت پاسخ می‌دهند."));
      }
    } catch {
      status.textContent = "خواندن پیام‌ها ممکن نشد. کمی بعد دوباره تلاش کنید.";
    } finally {
      readingHistory = false;
    }
  };
  const openChat = trigger => {
    if (supportChat.open) return;
    opener = trigger;
    supportChat.showModal();
    dismissNotice?.();
    panel.scrollTop = 0;
    refreshHistory();
    if (history) refreshTimer = setInterval(refreshHistory, 20000);
  };
  for (const trigger of document.querySelectorAll("[data-open-support]")) {
    trigger.addEventListener("click", event => {
      if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      event.preventDefault();
      trigger.closest("dialog[open]")?.close();
      openChat(trigger);
    });
  }
  supportChat.addEventListener("close", () => {
    clearInterval(refreshTimer);
    const target = opener?.closest("dialog:not([open])") ? document.querySelector(".support-dock") : opener;
    target?.focus();
  });
  const topics = [...supportChat.querySelectorAll("[data-topic]")];
  for (const button of topics) {
    button.addEventListener("click", () => {
      for (const option of topics) option.setAttribute("aria-pressed", String(option === button));
      bot.textContent = `ربات: ${topicReplies[button.dataset.topic]}`;
      bot.hidden = false;
      if (compose) {
        compose.elements.subject.value = button.dataset.topic;
        compose.hidden = false;
        compose.scrollIntoView({block: "nearest"});
        compose.elements.message.focus({preventScroll: true});
      }
      if (guest) guest.hidden = false;
    });
  }
  compose?.addEventListener("submit", async event => {
    event.preventDefault();
    const button = compose.querySelector("button");
    button.disabled = true;
    status.textContent = "";
    try {
      const response = await fetch(compose.action, {method: "POST", body: new FormData(compose), headers: {Accept: "application/json"}});
      if (!response.ok || response.redirected) throw new Error();
      const {id} = await response.json();
      compose.elements.message.value = "";
      status.textContent = `پیام شمارهٔ ${id.toLocaleString("fa-IR", {useGrouping: false})} ثبت شد.`;
      await refreshHistory();
      status.scrollIntoView({block: "nearest"});
    } catch {
      status.textContent = "ارسال پیام ممکن نشد. متن شما در فرم باقی مانده است.";
    } finally {
      button.disabled = false;
    }
  });
  if (new URLSearchParams(location.search).get("chat") === "1") {
    openChat(document.querySelector(".support-dock"));
  }
}
