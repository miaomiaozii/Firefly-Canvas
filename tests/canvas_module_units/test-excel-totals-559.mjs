import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInContext} from 'node:vm';
import {createCanvasContext} from './harness.mjs';

const source = readFileSync(new URL('../../static/js/excel-import.js', import.meta.url), 'utf8');

function preview(plan) {
    const {ctx} = createCanvasContext();
    ctx.excelImportCanvas = {};
    const importer = runInContext(`${source}\nExcelImport`, ctx);
    importer.showPlanPreview({plan});
    const [overlay] = ctx.document.body.children;
    const [card] = overlay.children;
    return card.children.find(el => el.className === 'excel-preview-content');
}

test('Excel preview exposes physical skipped rows and a reason even without tasks', () => {
    const content = preview({tasks: [], skipped_rows: [
        {source_row: '图片方案!4', skip_reason: 'summary'},
        {source_row: '<b>其他表</b>!9', skip_reason: 'summary'},
    ]});
    const details = content.children.find(el => el.tagName === 'DETAILS');
    assert.ok(details, 'skipped rows should be listed in the preview');
    const [summary, list] = details.children;
    assert.equal(summary.textContent, '已跳过 2 行');
    assert.deepEqual(list.children.map(li => li.textContent), [
        '图片方案!4：合计/总计行（无任务需求）',
        '<b>其他表</b>!9：合计/总计行（无任务需求）',
    ]);
    assert.ok(list.children.every(li => li.innerHTML === ''), 'sheet names must be rendered as text');
});

test('Excel preview omits the skipped section for old and empty responses', () => {
    for (const plan of [{tasks: []}, {tasks: [], skipped_rows: []}]) {
        assert.equal(preview(plan).children.some(el => el.tagName === 'DETAILS'), false);
    }
});
