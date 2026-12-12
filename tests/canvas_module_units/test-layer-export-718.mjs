import assert from 'node:assert/strict';
import test from 'node:test';
import {loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const image = (id, extra={}) => ({asset_id:id, url:'/api/project-library/unit-392/media/'+id, width:32, height:40, ...extra});
const video = image('movie', {kind:'video'});

function setup(images, members=[]){
    const {ctx,harness,node} = editor([{id:'g', type:'smart-group', title:'山/海', images,
        items:members.map(m => m.id)}, ...members]);
    loadModules(ctx, ['canvas-download.js']);
    const dialog = harness.element('smartLayerExportDialog', 'dialog');
    const controls = {};
    dialog.querySelector = key => controls[key] ??= harness.makeElement();
    const calls = [];
    ctx.fetch = async (url, options) => {
        calls.push([url, JSON.parse(options.body)]);
        return {ok:true, headers:{get:()=>null}, blob:async()=>({size:357})};
    };
    ctx.URL = {createObjectURL:()=> 'blob:layers'};
    const part = name => dialog.querySelector('['+name+']');
    return {ctx, dialog, calls, part, menu:()=>ctx.smartGroupToolbarHtml(node()),
        open:()=>ctx.runSmartGroupToolbarAction('g','export-layers')};
}

test('group export stays visible with a reason but cannot submit a non-image group', () => {
    const e = setup([video]);
    assert.match(e.menu(), /data-smart-group-action="export-layers"[^>]*disabled[^>]*title="smart.groupNoImages"/);
    e.open();
    assert.equal(e.dialog.open, false);
    assert.match(setup([image('a')]).menu(), /data-smart-group-action="export-layers"(?![^>]*disabled)/);
});

test('PS stack previews top first; export uses indexed bottom first, skips non-images and records one download', async () => {
    const e = setup([image('top',{name:'山<&',layer_index:2}), video,
        image('base',{label:'底',layer_index:0,width:60}),image('mid',{name:'雾',layer_index:1})]);
    await e.open();
    assert.equal(e.dialog.open,true);
    assert.match(e.part('data-rows').innerHTML,/山&lt;&amp;[\s\S]*雾[\s\S]*底/);
    assert.match(e.part('data-warning').textContent,/smart.layerExportSkipped/);
    assert.match(e.part('data-warning').textContent,/smart.layerExportMismatch/);
    assert.equal(e.part('value="psd"').checked,true);
    const first = e.part('data-export').onclick();
    await e.part('data-export').onclick();
    await first;
    assert.deepEqual(e.calls,[['/api/project-library/unit-392/layer-exports/psd', {
        group_node_id:'g', filename:'山_海.psd',layers:[
            {asset_id:'base',name:'底'}, {asset_id:'mid',name:'雾'}, {asset_id:'top',name:'山<&'}
        ]
    }]]);
    const [record] = e.ctx.canvasDownloadRecords();
    assert.equal(record.filename,'山_海.psd');
    assert.equal(record.packed,3);
    assert.equal(record.bytes,357);
    assert.equal(e.dialog.open,false);
});

test('reverse reading order also changes the bottom size and numbered PNG archive, not group membership', async () => {
    const e = setup([image('own',{name:'海',width:55})], ['right','left'].map((id,i)=>({
        id, type:'smart-image', title:id, scale:1, x:280-i*240, y:50, w:200, h:200, images:[image(id)]
    })));
    await e.open();
    assert.equal(e.dialog.open,true);
    assert.match(e.part('data-size').textContent,/55/);
    e.part('data-reverse').onclick();
    assert.match(e.part('data-size').textContent,/32/);
    e.part('value="png"').checked=true;
    e.part('value="psd"').checked=false;
    e.dialog.onchange();
    assert.doesNotMatch(e.part('data-warning').textContent,/smart.layerExportMismatch/);
    await e.part('data-export').onclick();
    const [[url,body]]=e.calls;
    assert.equal(url,'/api/canvas-assets/download');
    assert.deepEqual(body.items.map(i=>i.name),['01_right.png','02_left.png','03_海.png']);
    assert.ok(body.items.every(i=>i.layer_png===true));
});

test('PNG stays enabled when a PSD limit is exceeded and the reason is shown immediately', async () => {
    for(const images of [Array(33).fill(image('a')),Array(7).fill(image('a',{width:4096,height:4096})),
        [image('a',{name:'图'.repeat(256)})]]){
        const e=setup(images);
        await e.open();
        assert.equal(e.dialog.open,true);
        assert.equal(e.part('value="psd"').disabled,true);
        assert.equal(e.part('value="png"').checked,true);
        assert.match(e.part('data-warning').textContent,/smart.layerExport.*Limit/);
    }
});
