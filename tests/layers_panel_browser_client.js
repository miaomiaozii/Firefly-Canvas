// Observe the actual pointer gesture and brush bitmap; the runner sends input via CDP.
(() => {
    'use strict';

    const events = [];
    for (const type of ['pointerdown', 'pointermove', 'pointerup', 'click']) {
        document.addEventListener(type, event => {
            const target = event.target;
            if (!event.isTrusted || !(target instanceof Element)) return;
            const control = target.closest('[data-image-edit-mode], #layerImportBrushBtn, #imageEditApplyBtn');
            if (type === 'click' && control) {
                events.push({type, control: control.dataset.imageEditMode || control.id});
            } else if (type.startsWith('pointer') && target.id === 'editDrawCanvas' &&
                       (type !== 'pointermove' || event.buttons === 1)) {
                events.push({type, x: event.clientX, y: event.clientY});
            }
        }, true);
    }

    window.layersPanelEvidence = {
        events,
        brushBitmap(points) {
            const canvas = document.getElementById('editDrawCanvas');
            const {width, height} = canvas;
            const data = canvas.getContext('2d').getImageData(0, 0, width, height).data;
            let alphaPixels = 0;
            for (let i = 3; i < data.length; i += 4) {
                if (data[i]) alphaPixels++;
            }
            const samples = points.map(([x, y]) => {
                const offset = (Math.floor(y * height) * width + Math.floor(x * width)) * 4;
                return Array.from(data.subarray(offset, offset + 4));
            });
            return {size: [width, height], alphaPixels, samples};
        },
        rows() {
            return Array.from(document.querySelectorAll('#layerList .layer-row'), row => ({
                id: row.dataset.layerId,
                hidden: row.classList.contains('layer-hidden'),
            }));
        },
        point(selector, x, y) {
            const el = document.querySelector(selector);
            if (!el || el.matches(':disabled')) return null;
            const rect = el.getBoundingClientRect();
            const px = rect.left + rect.width * x;
            const py = rect.top + rect.height * y;
            return el.contains(document.elementFromPoint(px, py)) ? {x: px, y: py} : null;
        },
        original() {
            const img = document.getElementById('cropImage');
            return {
                open: document.querySelector('#imageEditModal.open') !== null,
                loaded: img.complete,
                size: [img.naturalWidth, img.naturalHeight],
                src: img.currentSrc ? new URL(img.currentSrc).pathname : '',
            };
        },
    };
})();
