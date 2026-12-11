import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, loadModules} from './harness.mjs';

const u32 = value => [value >>> 24, value >>> 16 & 255, value >>> 8 & 255, value & 255];
const le32 = value => u32(value).reverse();
const ascii = str => Array.from(str, char => char.charCodeAt(0));
const chunk = (type, bytes) => [...u32(bytes.length), ...ascii(type), ...bytes, 0, 0, 0, 0];
const riffChunk = (type, bytes) => [...ascii(type), ...le32(bytes.length), ...bytes, ...(bytes.length % 2 ? [0] : [])];
const exifRotate90 = [0x49, 0x49, 42, 0, 8, 0, 0, 0, 1, 0, 0x12, 1, 3, 0, 1, 0, 0, 0, 6, 0, 0, 0, 0, 0, 0, 0];

function png(width, height, colorType, chunks = []){
    return new Blob([new Uint8Array([
        137, 80, 78, 71, 13, 10, 26, 10,
        ...chunk('IHDR', [...u32(width), ...u32(height), 8, colorType, 0, 0, 0]),
        ...chunks.flat(), ...chunk('IDAT', []), ...chunk('IEND', []),
    ])]);
}

function jpeg(){
    const exif = [...ascii('Exif\0\0'), ...exifRotate90];
    return new Blob([new Uint8Array([
        0xff, 0xd8, 0xff, 0xe1, 0, exif.length + 2, ...exif,
        0xff, 0xc0, 0, 11, 8, 0, 2, 0, 3, 1, 1, 0x11, 0, 0xff, 0xd9,
    ])]);
}

function webp(flags){
    const contents = riffChunk('VP8X', [flags, 0, 0, 0, 1, 0, 0, 1, 0, 0]);
    return new Blob([new Uint8Array([...ascii('RIFF'), ...le32(contents.length + 4), ...ascii('WEBP'), ...contents])]);
}

function setup(width, height, rgba){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['canvas-core.js']);
    const decoded = [], allocated = [];
    let closed = 0;
    ctx.createImageBitmap = async(blob, options) => {
        decoded.push({blob, options});
        return {width:options.resizeWidth ?? width, height:options.resizeHeight ?? height, close(){ closed += 1; }};
    };
    ctx.document.createElement = tag => {
        assert.equal(tag, 'canvas');
        allocated.push(tag);
        const canvas = {
            getContext: () => ({
                drawImage(){},
                getImageData(_x, _y, w, h){
                    const data = new Uint8ClampedArray(w * h * 4);
                    for(let i = 0; i < data.length; i += 4){
                        data.set(rgba.length === 4 ? rgba : rgba.slice(i, i + 4), i);
                    }
                    return {data};
                },
                createImageData(w, h){ return {data:new Uint8ClampedArray(w * h * 4)}; },
                putImageData(image){ canvas.pixels = image.data; },
            }),
        };
        return canvas;
    };
    return {preview:ctx.previewConnectedLocalEditMask, decoded, allocated, closed:() => closed};
}

const black = [0, 0, 0, 255], white = [255, 255, 255, 255], gray = [128, 128, 128, 255];
const transparent = [0, 0, 0, 0];
const alphaPixels = (...alphas) => alphas.flatMap(alpha => [0, 0, 0, alpha]);

function overlayAlpha(result){
    return Array.from(result.overlay.pixels).filter((_, index) => index % 4 === 3);
}

test('format, limits, EXIF-oriented aspect, and missing alpha are checked before pixel decoding', async() => {
    const {preview, decoded, allocated} = setup(1, 1, white);
    assert.equal((await preview(new Blob(['GIF89a']), 1, 1)).error, 'format');
    assert.equal((await preview(png(16385, 1, 0), 1, 1)).error, 'tooLarge');
    assert.equal((await preview(png(12500, 12500, 0), 1, 1)).error, 'tooLarge');
    for(const blob of [jpeg(), png(3, 2, 0, [chunk('eXIf', exifRotate90)])]){
        const badAspect = await preview(blob, 3, 2);
        assert.equal(badAspect.error, 'aspect');
        assert.equal(badAspect.fitRequired, true);
        assert.deepEqual([badAspect.width, badAspect.height], [2, 3]);
        assert.equal(badAspect.overlay, null);
    }
    assert.equal((await preview(png(102, 100, 0), 100, 100)).error, 'aspect');
    assert.equal((await preview(png(1, 1, 2), 1, 1, {channel:'alpha'})).error, 'alpha');
    assert.deepEqual(decoded, []);
    assert.deepEqual(allocated, []);
});

test('alpha presence is independent of actual alpha values; PNG tRNS and WebP VP8X count', async() => {
    const {preview} = setup(2, 2, black);
    for(const [name, blob] of [
        ['PNG RGBA', png(2, 2, 6)],
        ['PNG palette tRNS', png(2, 2, 3, [chunk('tRNS', [0, 255])])],
        ['PNG RGB tRNS', png(2, 2, 2, [chunk('tRNS', [0, 1, 0, 2, 0, 3])])],
        ['WebP with alpha flag', webp(0x10)],
    ]){
        const result = await preview(blob, 2, 2, {channel:'alpha'});
        assert.equal(result.error, null, name);
        assert.equal(result.whiteRatio, 1);
        assert.equal(result.touchesAllEdges, true);
        assert.deepEqual(overlayAlpha(result), [115, 115, 115, 115]);
        assert.deepEqual(Array.from(result.overlay.pixels.slice(0, 4)), [255, 0, 0, 115]);
    }
});

test('auto uses alpha for low-variance black artwork, honors gray, and inverts before alignment', async() => {
    const {preview, closed} = setup(2, 2, alphaPixels(0, 255, 128, 255));
    const result = await preview(png(2, 2, 6, [chunk('acTL', [...u32(2), ...u32(0)])]), 2, 2);
    assert.equal(result.error, null);
    assert.equal(result.whiteRatio, .75);
    assert.equal(result.softEdge, true);
    assert.equal(result.animated, true);
    assert.deepEqual(overlayAlpha(result), [0, 115, 58, 115]);
    assert.equal(closed(), 1);
    assert.equal((await preview(png(2, 2, 6), 2, 2, {channel:'luma'})).error, 'empty');
    assert.equal((await preview(png(2, 2, 6), 2, 2, {invert:true})).whiteRatio, .25);
});

test('auto falls back to black-matte 601 for varying opaque colors and warns on saturated opaque pixels', async() => {
    const red = [255, 0, 0, 255];
    const green = [0, 255, 0, 255];
    const {preview} = setup(2, 2, [...transparent, ...red, ...green, ...gray]);
    const result = await preview(png(2, 2, 6), 2, 2);
    assert.equal(result.whiteRatio, .5);
    assert.equal(result.saturated, true);
    assert.deepEqual(overlayAlpha(result), [0, 34, 68, 58]);
    const diluted = setup(1, 1, [255, 255, 255, 127]);
    const matted = await diluted.preview(png(1, 1, 6), 1, 1, {channel:'luma'});
    assert.equal(matted.error, 'empty');
    assert.equal(matted.softEdge, true);
});

test('alpha, saturation, soft edges, and the 1% ratio use strict boundaries', async() => {
    const noAutoAlpha = setup(2, 1, alphaPixels(250, 255));
    assert.equal((await noAutoAlpha.preview(png(2, 1, 6), 2, 1)).error, 'empty');
    const perChannel = setup(3, 1, [...transparent, [0, 0, 0, 255], [24, 0, 0, 255]].flat());
    assert.equal((await perChannel.preview(png(3, 1, 6), 3, 1)).error, 'empty');
    const pixels = [[255, 127, 127, 128], ...Array(9).fill([254, 127, 127, 255]), ...Array(5).fill(transparent)].flat();
    const saturation = setup(15, 1, pixels);
    assert.equal((await saturation.preview(png(15, 1, 6), 15, 1, {channel:'luma'})).saturated, false);
    const twoPercent = setup(100, 1, [...white, ...gray, ...gray, ...Array(97).fill(black).flat()]);
    assert.equal((await twoPercent.preview(png(100, 1, 0), 100, 1)).softEdge, false);
    const ratio = setup(101, 100, white);
    const result = await ratio.preview(png(101, 100, 0), 100, 100);
    assert.equal(result.error, null);
    assert.equal(result.fitRequired, false);
    assert.equal(ratio.decoded[0].options.imageOrientation, 'from-image');
});

test('BILINEAR resamples before threshold and all three fits align in source space', async() => {
    const {preview} = setup(2, 1, [...black, ...white]);
    const blob = png(2, 1, 2);
    const scaled = await preview(blob, 4, 2);
    assert.equal(scaled.fitRequired, false);
    assert.equal(scaled.softEdge, true);
    assert.equal(scaled.whiteRatio, .5);
    assert.deepEqual(overlayAlpha(scaled).slice(0, 4), [0, 29, 86, 115]);
    const stretch = await preview(blob, 4, 4, {fit:'stretch'});
    assert.equal(stretch.fitRequired, true);
    assert.equal(stretch.whiteRatio, .5);
    const contain = await preview(blob, 4, 4, {fit:'contain'});
    assert.equal(contain.whiteRatio, .25);
    assert.equal(contain.touchesAllEdges, false);
    assert.deepEqual(overlayAlpha(contain).slice(0, 4), [0, 0, 0, 0]);
    const invertContain = await preview(blob, 4, 4, {fit:'contain', invert:true});
    assert.deepEqual(overlayAlpha(invertContain).slice(0, 4), [0, 0, 0, 0]);
    assert.equal((await preview(blob, 4, 4, {fit:'cover'})).whiteRatio, .5);
});

test('contain uses the same centered half-even rounding as server Pillow', async() => {
    const landscape = await setup(2, 1, white).preview(png(2, 1, 0), 3, 3, {fit:'contain'});
    assert.deepEqual(overlayAlpha(landscape), [115, 115, 115, 115, 115, 115, 0, 0, 0]);
    const portrait = await setup(1, 2, white).preview(png(1, 2, 0), 3, 3, {fit:'contain'});
    assert.deepEqual(overlayAlpha(portrait), [115, 115, 0, 115, 115, 0, 115, 115, 0]);
});

test('bounded display keeps exact per-pixel stats for an unsampled source, and large analysis is marked approximate', async() => {
    const exact = setup(3000, 1, [...white, ...new Array(2999).fill(black).flat()]);
    const result = await exact.preview(png(3000, 1, 2), 3000, 1);
    assert.equal(result.error, null);
    assert.equal(result.whiteRatio, 1 / 3000);
    assert.equal(result.approximate, false);
    assert.ok(result.overlay.width < 3000);
    const large = setup(16000, 8000, white);
    const reduced = await large.preview(png(16000, 8000, 2), 16000, 8000);
    assert.equal(reduced.approximate, true);
    assert.equal(reduced.whiteRatio, 1);
    assert.ok(large.decoded[0].options.resizeWidth < 16000);
});
