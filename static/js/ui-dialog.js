/* #347：统一应用内确认/输入对话框（替换浏览器原生确认框与输入框）。
 *
 * 约定（见 issue #347）：
 * - 原生对话框阻塞页面、样式不统一，且用户勾「禁止此页再显示对话框」后原生
 *   confirm 恒为 false → 删除类操作会静默失败。全部改为应用内对话框。
 * - ffDialog.ask(...)   → Promise<boolean>        确认/取消
 * - ffDialog.input(...) → Promise<string | null>  输入，空输入/取消 → null
 *
 * 命名刻意避开 confirm/prompt 字样：tests/test_canvas_frontend_sources.py 的
 * TestNoNativeDialogs 守卫扫描 `(?<![\w$])(confirm|prompt)\s*\(`，方法名带
 * `.` 前缀也会误伤，故 ask/input。
 *
 * 本文件零依赖（classic script，独立可加载），在 product 页 ui-toast.js 之后、
 * 业务脚本之前加载。样式首次调用时注入，跟随主题变量（--panel/--line/--text/
 * --accent/--danger 由 studio-foundation.css 提供，同 ui-toast.js 口径）。
 * 层级 z-index 9999：与既有应用内对话框同级（后追加的 DOM 覆盖先开的，
 * 支持嵌套确认），低于 toast 根（10000），对话框开着时 toast 仍可见可点。
 */
(function () {
  "use strict";
  if (window.ffDialog) return; // 重复加载保护

  var STYLE_ID = "ff-dialog-styles";
  var APPROVAL_DELAY_MS = 400;
  var current = null;
  var announcement = null;

  var CSS = [
    ".ff-dialog-backdrop{position:fixed;inset:0;z-index:9999;background:var(--modal-backdrop);",
    "display:flex;align-items:center;justify-content:center;animation:ff-dialog-fade .14s ease-out;}" /* 与 .asset-delete-warning-backdrop 同级；嵌套时（B7）后追加的 DOM 胜出，仍在 toast 根（10000）之下 */,
    "@keyframes ff-dialog-fade{from{opacity:0}to{opacity:1}}",
    ".ff-dialog-card{width:min(420px,calc(100vw - 40px));background:var(--panel);color:var(--text);",
    "border:1px solid var(--line);border-radius:14px;padding:18px;",
    "box-shadow:0 24px 64px color-mix(in srgb,var(--shadow-color) 24%,var(--transparent));animation:ff-dialog-in .16s cubic-bezier(.2,0,0,1);}",
    "@keyframes ff-dialog-in{from{opacity:0;transform:translateY(10px) scale(.98)}to{opacity:1;transform:none}}",
    ".ff-dialog-title{margin:0 0 8px;font:600 15px/1.4 var(--font-sans,system-ui,sans-serif);}",
    ".ff-dialog-message{margin:0 0 16px;font:400 13px/1.6 var(--font-sans,system-ui,sans-serif);opacity:.85;",
    "white-space:pre-line;word-break:break-word;}",
    ".ff-dialog-actions{display:flex;justify-content:flex-end;gap:8px;}",
    ".ff-dialog-btn{border:1px solid var(--line);background:transparent;color:var(--text);",
    "border-radius:9px;padding:7px 16px;cursor:pointer;font:600 13px/1.4 var(--font-sans,system-ui,sans-serif);}",
    ".ff-dialog-btn:hover{opacity:.85}",
    ".ff-dialog-btn[aria-disabled=true]{opacity:.55;cursor:default}",
    ".ff-dialog-announcement{position:absolute;width:1px;height:1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}",
    ".ff-dialog-btn-primary{background:var(--accent);border-color:var(--accent);color:var(--accent-text);}",
    ".ff-dialog-btn-danger{background:var(--danger);border-color:var(--danger);color:var(--panel);}",
    ".ff-dialog-field-label{display:block;margin:0 0 6px;font:600 12px/1.4 var(--font-sans,system-ui,sans-serif);opacity:.8;}",
    ".ff-dialog-input{display:block;width:100%;box-sizing:border-box;padding:8px 10px;margin:0 0 16px;",
    "border:1px solid var(--line);border-radius:8px;background:var(--soft);color:var(--text);",
    "font:400 13px/1.5 var(--font-sans,system-ui,sans-serif);resize:vertical;}",
    ".ff-dialog-input:focus{outline:2px solid var(--accent);outline-offset:-1px;}"
  ].join("");

  function ensureStyles() {
    if (document.getElementById(STYLE_ID)) return;
    var style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = CSS;
    document.head.appendChild(style);
  }

  function ensureAnnouncement() {
    if (announcement || !document.body) return;
    ensureStyles();
    announcement = document.createElement("div");
    announcement.className = "ff-dialog-announcement";
    announcement.setAttribute("role", "alert");
    document.body.appendChild(announcement);
  }
  if (document.body) ensureAnnouncement();
  else document.addEventListener("DOMContentLoaded", ensureAnnouncement, {once:true});

  function composing(e) {
    return e.isComposing || e.keyCode === 229;
  }

  function announce(text) {
    ensureAnnouncement();
    if (announcement) announcement.textContent = text;
  }

  function guardApproval(button, openedAt = performance.now()) {
    var notBefore = openedAt + APPROVAL_DELAY_MS;
    var spaceArmed = false;
    var ready = () => performance.now() >= notBefore;
    if (!ready()) {
      button.setAttribute("aria-disabled", "true");
      setTimeout(() => button.removeAttribute("aria-disabled"), Math.ceil(notBefore - performance.now()));
    }
    function block(e) {
      e.preventDefault();
      e.stopPropagation();
    }
    button.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" && e.key !== " ") return;
      spaceArmed = e.key === " " && !e.repeat && !composing(e) && ready();
      if (e.repeat || composing(e) || !ready()) block(e);
    });
    // Space activates on keyup: a press begun elsewhere, during cooldown, or held through a repeat is not approval.
    button.addEventListener("keyup", function (e) {
      if (e.key !== " ") return;
      if (!spaceArmed || composing(e)) block(e);
      spaceArmed = false;
    });
    button.addEventListener("blur", () => { spaceArmed = false; });
    return ready;
  }

  function open(opts, kind, resolve) {
    // 后开的对话框抢占：前一个按「取消」语义 settle，避免悬挂 Promise
    if (current) current.finish(current.dismissed);
    var dismissed = kind === "ask" && !opts.distinguishDismissal ? false : null;
    var background = kind === "ask" && opts.activation === "background";
    if (!document.body) { resolve(dismissed); return; }
    ensureStyles();
    var previousFocus = document.activeElement;

    var backdrop = document.createElement("div");
    backdrop.className = "ff-dialog-backdrop";
    backdrop.addEventListener("mousedown", function (e) {
      if (e.target !== backdrop) return;
      e.preventDefault();
      finish(dismissed);
    });

    var card = document.createElement("div");
    card.className = "ff-dialog-card";
    card.setAttribute("role", kind === "ask" ? "alertdialog" : "dialog");
    if (!background) card.setAttribute("aria-modal", "true");

    var title = document.createElement("h3");
    title.className = "ff-dialog-title";
    title.id = "ff-dialog-title";
    title.textContent = String(opts.title || "");
    if (title.textContent) card.setAttribute("aria-labelledby", title.id);
    card.appendChild(title);

    var message = document.createElement("p");
    message.className = "ff-dialog-message";
    message.id = "ff-dialog-message";
    message.textContent = String(opts.message || ""); // textContent：内容可能含用户输入/文件名
    if (opts.statusText) {
      var status = document.createElement("span");
      status.setAttribute("data-ff-dialog-status", "");
      status.setAttribute("role", "timer");
      status.textContent = String(opts.statusText);
      if (message.textContent) message.appendChild(document.createElement("br"));
      message.appendChild(status);
    }
    if (opts.scrollMessage) {
      message.style.maxHeight = '55vh';
      message.style.overflowY = 'auto';
      message.tabIndex = 0;
    }
    if (message.textContent || opts.statusText) {
      card.setAttribute("aria-describedby", message.id);
      card.appendChild(message);
    }

    var input = null;
    var actions = document.createElement("div");
    actions.className = "ff-dialog-actions";
    var cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "ff-dialog-btn";
    cancelBtn.textContent = String(opts.cancelText || "");
    var okBtn = document.createElement("button");
    okBtn.type = "button";
    okBtn.className = "ff-dialog-btn " + (kind === "ask" && opts.danger ? "ff-dialog-btn-danger" : "ff-dialog-btn-primary");
    okBtn.textContent = kind === "ask" ? String(opts.confirmText || "") : String(opts.okText || "");

    if (kind === "input") {
      input = document.createElement(opts.multiline ? "textarea" : "input");
      input.className = "ff-dialog-input";
      if (input.tagName === "TEXTAREA") {
        input.rows = 3;
        input.placeholder = String(opts.placeholder || "");
      } else {
        input.setAttribute("type", "text");
        input.placeholder = String(opts.placeholder || "");
      }
      if (opts.label) {
        var label = document.createElement("label");
        label.className = "ff-dialog-field-label";
        label.textContent = String(opts.label);
        card.appendChild(label);
      }
      input.value = String(opts.value == null ? "" : opts.value);
      card.appendChild(input);
    }

    var settled = false;
    function close() {
      if (settled) return false;
      settled = true;
      var restore = !background || card.contains(document.activeElement) || document.activeElement === document.body;
      document.removeEventListener("keydown", onKey, true);
      if (current && current.backdrop === backdrop) current = null;
      backdrop.remove();
      if (background && announcement) announcement.textContent = "";
      if (restore) {
        var target = previousFocus?.isConnected ? previousFocus : opts.restoreFocus?.();
        target?.focus?.({preventScroll:true});
      }
      return true;
    }
    function finish(result) {
      if (close()) resolve(result);
    }
    function onKey(e) {
      if (composing(e)) return;
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        finish(dismissed);
      } else if (background && e.key === "Tab" && !card.contains(document.activeElement)) {
        // The composer can be far from the prompt in DOM order; Tab provides a direct, deliberate entry.
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) cancelBtn.focus({preventScroll:true});
      } else if (kind === "input" && e.key === "Enter" && !e.shiftKey && !e.repeat) {
        e.preventDefault();
        finish(input.value.trim() ? input.value : null);
      }
    }

    cancelBtn.addEventListener("click", function () { finish(kind === "ask" ? false : null); });
    okBtn.addEventListener("click", function () {
      if (kind === "input") finish(input.value.trim() ? input.value : null);
      else if (mayApprove()) finish(true);
    });
    // 一次 Escape 只关最顶层（与 smart-canvas 快捷键层的口径一致）
    document.addEventListener("keydown", onKey, true);
    card.appendChild(actions);
    actions.appendChild(cancelBtn);
    actions.appendChild(okBtn);
    backdrop.appendChild(card);
    if (background) announce([title.textContent, message.textContent].filter(Boolean).join(" — "));
    document.body.appendChild(backdrop);
    var mayApprove = kind === "ask" ? guardApproval(okBtn) : null;
    current = {backdrop, finish, dismissed, close};
    if (!background) (input || (opts.danger ? cancelBtn : okBtn)).focus({preventScroll:true});
    if (input && input.select) input.select();
  }

  window.ffDialog = {
    // Use activation:"background" when the request arrives independently of the current interaction.
    ask: function (opts) {
      return new Promise(function (resolve) { open(opts || {}, "ask", resolve); });
    },
    // Agent decisions arrive asynchronously; hiding must not record a rejection (#534, #556).
    askDecision: function (opts) {
      return new Promise(function (resolve) { open({activation:"background", ...opts, distinguishDismissal:true}, "ask", resolve); });
    },
    guardApproval: guardApproval,
    announce: announce,
    // {title, message, label, value, placeholder, multiline, okText, cancelText} → Promise<string|null>
    input: function (opts) {
      return new Promise(function (resolve) { open(opts || {}, "input", resolve); });
    },
    // #389：外部静默关闭当前对话框——故意不 settle promise（调用方必须保证其后续
    // 处理会被自身状态守卫短路，如 agent 确认卡的 state.confirm 守卫），否则
    // Promise 悬挂。用于服务端已把待决确认终结、模态不得再触发决议的场景。
    close: function () { current?.close(); },
    // #611: release pending callers without accepting or rejecting an Agent approval.
    dismiss: function () { if (current) current.finish(current.dismissed); }
  };
})();
