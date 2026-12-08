import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const root = process.env.FIREFLY_SETTINGS_SOURCE_ROOT || fileURLToPath(new URL('../../', import.meta.url));
const readSource = path => readFileSync(join(root, path), 'utf8');
const markup = readSource('static/global-settings.html').replace(/<!--[\s\S]*?-->/g, '');

test('#622 the existing preference Save follows the editable controls in DOM order', () => {
    assert.equal([...markup.matchAll(/\bid="savePreferences"/g)].length, 1);
    const panel = markup.match(/<section\b[^>]*\bid="preferencesPanel"[^>]*>([\s\S]*?)<\/section>/)?.[1];
    assert.ok(panel, 'the preferences panel still owns its Save control');
    const controls = [...panel.matchAll(/<(?:button|select|input|textarea)\b[^>]*>/g)].map(([tag]) => tag);
    assert.deepEqual(controls.map(tag => tag.match(/\bid="([^"]+)"/)?.[1]), [
        'themeSelect', 'upstreamDirect', 'savePreferences',
    ]);
    assert.match(controls.at(-1), /\btype="button"/);
    assert.match(controls.at(-1), /\bdisabled\b/);
    for (const tag of controls) assert.doesNotMatch(tag, /\btabindex\s*=/i);
});

test('#622 the group captions match the Chinese dictionary and keep their English translations', () => {
    const messages = {};
    vm.runInNewContext(readSource('static/js/i18n/studio.js'), {
        window: { StudioI18n: { register: entries => Object.assign(messages, entries) } },
    });
    const captions = [...markup.matchAll(/<p\b[^>]*\bdata-i18n="([^"]+)"[^>]*>([^<]*)<\/p>/g)];
    for (const [key, zh, en] of [
        ['globalSettings.groupCommon', '常用', 'General'],
        ['globalSettings.groupAgent', '智能体', 'Agent'],
        ['globalSettings.groupConnections', '连接与运行', 'Connections and activity'],
    ]) {
        assert.equal(messages[key]?.zh, zh, key);
        assert.equal(messages[key]?.en, en, key);
        assert.equal(captions.find(([, id]) => id === key)?.[2], zh, `${key} markup fallback`);
    }
});
