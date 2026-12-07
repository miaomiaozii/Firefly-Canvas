// @ts-check

(function () {
    const toolbar = /** @type {HTMLElement | null} */ (document.querySelector('.smart-top-left.smart-toolbar'));
    const localWindow = /** @type {Window & {StudioI18n?: {t: (key: string) => string}}} */ (window);
    const id = 'smartToolbarTooltip';
    if (!toolbar || document.getElementById(id)) return;

    const tip = document.createElement('div');
    tip.id = id;
    tip.className = 'smart-toolbar-tooltip';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    document.body.append(tip);

    /** @type {HTMLButtonElement | null} */
    let owner = null;
    /** @type {string | null} */
    let hiddenTitle = null;
    let hoverTimer = 0;

    /** @param {EventTarget | null} target */
    function buttonAt(target) {
        const button = target instanceof Element ? target.closest('button') : null;
        return button instanceof HTMLButtonElement && toolbar?.contains(button) ? button : null;
    }

    /** @param {HTMLButtonElement} button @param {boolean} add */
    function describe(button, add) {
        const previous = button.getAttribute('aria-describedby') || '';
        const descriptions = new Set(previous.split(/\s+/).filter(Boolean));
        if (add) descriptions.add(id);
        else descriptions.delete(id);
        const next = [...descriptions].join(' ');
        if (next && next !== previous) button.setAttribute('aria-describedby', next);
        else if (!next && previous) button.removeAttribute('aria-describedby');
    }

    function hide() {
        window.clearTimeout(hoverTimer);
        hoverTimer = 0;
        if (owner) {
            // A writer may have updated title in the same event as dismissal, before the observer ran.
            if (hiddenTitle !== null && !owner.hasAttribute('title')) owner.setAttribute('title', hiddenTitle);
            describe(owner, false);
        }
        owner = null;
        hiddenTitle = null;
        tip.hidden = true;
    }

    /** @param {HTMLButtonElement} button */
    function titleOf(button) {
        return button.getAttribute('title') ?? (button === owner ? hiddenTitle : null);
    }

    /** @param {HTMLButtonElement} button */
    function syncTitleName(button) {
        // #616 keeps the accessible name in the visible label and the shortcut in the title.
        if (button.hasAttribute('aria-labelledby')) return;
        const title = titleOf(button)?.trim();
        if (title && button.hasAttribute('data-toolbar-title-label') && button.getAttribute('aria-label') !== title) {
            button.setAttribute('aria-label', title);
        }
    }

    function paint() {
        if (!owner) return;
        if (!toolbar?.contains(owner) || owner.closest('[hidden]')) { hide(); return; }
        const anchor = owner.getBoundingClientRect();
        if (!anchor.width || !anchor.height) { hide(); return; }
        syncTitleName(owner);
        const title = titleOf(owner)?.trim();
        const label = owner.getAttribute('aria-label')?.trim();
        const text = owner.hasAttribute('data-toolbar-title-label') ? (title || label) : (label || title);
        if (!text) { hide(); return; }
        // While the custom hint is visible, keep the latest native value without showing both.
        if (owner.hasAttribute('title')) {
            hiddenTitle = owner.getAttribute('title');
            owner.removeAttribute('title');
        }
        const visual = window.visualViewport;
        const gutter = 8;
        const x = visual?.offsetLeft ?? 0;
        const y = visual?.offsetTop ?? 0;
        const viewWidth = visual?.width ?? window.innerWidth;
        const viewHeight = visual?.height ?? window.innerHeight;
        tip.style.maxWidth = `${Math.min(320, Math.max(0, viewWidth - 2 * gutter))}px`;
        tip.textContent = text;
        tip.hidden = false;
        const {width, height} = tip.getBoundingClientRect();
        const left = anchor.left + (anchor.width - width) / 2;
        const top = anchor.bottom + 6;
        tip.style.left = `${Math.max(x + gutter, Math.min(left, x + viewWidth - width - gutter))}px`;
        tip.style.top = `${Math.max(y + gutter, Math.min(top, y + viewHeight - height - gutter))}px`;
        describe(owner, true);
    }

    /** @param {HTMLButtonElement} button */
    function show(button) {
        hide();
        owner = button;
        paint();
    }

    function syncLabels() {
        if (!toolbar) return;
        for (const element of [toolbar, ...toolbar.querySelectorAll('[data-toolbar-label]')]) {
            const key = element.getAttribute('data-toolbar-label');
            const label = key && localWindow.StudioI18n?.t(key);
            if (label && label !== key && !element.hasAttribute('aria-labelledby')) element.setAttribute('aria-label', label);
        }
        for (const button of toolbar?.querySelectorAll('button[data-toolbar-title-label]') || []) {
            if (button instanceof HTMLButtonElement) syncTitleName(button);
        }
    }

    toolbar.addEventListener('pointerover', event => {
        const button = buttonAt(event.target);
        if (!button || button === buttonAt(event.relatedTarget) || event.pointerType === 'touch') return;
        if (button === owner) return;
        hide();
        hoverTimer = window.setTimeout(() => show(button), 400);
    });
    toolbar.addEventListener('pointerout', event => {
        const button = buttonAt(event.target);
        if (button && button !== buttonAt(event.relatedTarget)) hide();
    });
    toolbar.addEventListener('focusin', event => {
        const button = buttonAt(event.target);
        if (button?.matches(':focus-visible')) show(button);
    });
    toolbar.addEventListener('focusout', event => {
        const button = buttonAt(event.target);
        if (button && button !== buttonAt(event.relatedTarget)) hide();
    });
    // A blank-canvas click need not blur a keyboard-focused toolbar button.
    document.addEventListener('click', hide, true);
    document.addEventListener('keydown', event => { if (event.key === 'Escape') hide(); }, true);
    window.addEventListener('blur', hide);
    window.addEventListener('resize', paint);
    window.visualViewport?.addEventListener('resize', paint);
    window.visualViewport?.addEventListener('scroll', paint);
    window.addEventListener('studio-lang-change', syncLabels);
    new MutationObserver(records => {
        for (const {target, attributeName} of records) {
            if (attributeName === 'title' && target instanceof HTMLButtonElement) syncTitleName(target);
        }
        paint();
    }).observe(toolbar, {subtree: true, childList: true, attributes: true, attributeFilter: ['title', 'aria-label', 'hidden']});
    syncLabels();
})();
