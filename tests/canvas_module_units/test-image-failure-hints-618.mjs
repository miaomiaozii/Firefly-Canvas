import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { createCanvasContext, evaluate, globalFunction, loadModules } from './harness.mjs';

function failureReason(locale) {
    const { ctx } = createCanvasContext();
    const catalog = {};
    ctx.window.StudioI18n = {
        register: entries => Object.assign(catalog, entries),
        t: key => catalog[key]?.[locale] ?? key,
    };
    evaluate(ctx, readFileSync(new URL('../../static/js/i18n/smart-canvas.js', import.meta.url), 'utf8'));
    loadModules(ctx, ['canvas-core.js']);
    return globalFunction(ctx, 'confirmedImageFailureReason');
}

const cases = [
    ['QUOTA_EXHAUSTED', '已暂停剩余生成；请充值或更换服务商。', '请充值，或在设置里换一个服务商。', 'Add credit, or choose another provider in Settings.'],
    ['INVALID_API_KEY', '已暂停剩余生成；请检查服务商密钥。', '请在设置里检查这个服务商的密钥。', "Check this provider's API key in Settings."],
    ['CONTENT_REJECTED', '提示词未被改写；请用户检查服务商内容政策。', '请修改提示词或参考图后再试。', 'Edit your prompt or reference images and try again.'],
    ['MODEL_UNAVAILABLE', '只可切换到确认过的备选模型；或请用户在设置里换服务商。', '请换一个模型，或在设置里换服务商。', 'Choose another model, or switch providers in Settings.'],
    ['TRANSIENT', '稍后可按相同参数重试。', '可以稍后重新生成。', 'You can try generating again later.'],
    ['RATE_LIMITED', '请等待服务商的限流窗口结束。', '可以稍后重新生成。', 'You can try generating again later.'],
    ['INVALID_PARAMS', '请检查模型支持的比例或尺寸。', '', ''],
    ['REF_UPLOAD_FAILED', '请检查参考图是否可访问。', '', ''],
    ['toString', 'Agent only', '', ''],
];

for (const [code, agentHint, zh, en] of cases) {
    test(`#618: ${code} uses browser guidance, not the Agent hint`, () => {
        for (const [locale, message, guidance, separator] of [
            ['zh', '生成类别', zh, '。'], ['en', 'Failure category', en, '. '],
        ]) {
            const reason = failureReason(locale);
            const expected = guidance ? message + separator + guidance : message;
            const failure = Object.freeze({ code, message, hint:agentHint });
            assert.equal(reason('private provider diagnostic', failure), expected);
            assert.equal(reason('', {code, message}), expected, 'old records may omit hint');
        }
    });
}

test('#618: UNKNOWN and old unstructured records retain the #607 response copy', () => {
    const reason = failureReason('zh');
    const unknown = {code:'UNKNOWN', message:'生成失败', hint:'Agent only'};
    assert.equal(reason('raw provider error', unknown), '服务商未能完成这次生成。可以检查模型设置，或稍后再试。');
    assert.equal(reason('桩 图片接口返回非 JSON 响应（状态 200）：raw provider payload', unknown), '服务商返回了无法读取的响应。');
    assert.equal(reason('生图接口没有返回图片数据', unknown), '服务商的响应中没有图片。');
    assert.equal(reason('生图接口没有返回图片数据', undefined), '服务商的响应中没有图片。');
    assert.equal(reason('raw provider error', {code:'QUOTA_EXHAUSTED'}), reason('raw provider error', undefined));
});
