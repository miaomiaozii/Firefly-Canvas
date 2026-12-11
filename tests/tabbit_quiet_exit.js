// Run with the same --task right before 'finish --discard'.
// A dirty canvas or settings page arms the #546 beforeunload guard, and closing it raises Chrome's
// native "leave site?" dialog, which steals the user's screen focus.
// The app's unload listeners still run (socket teardown etc.); they just cannot request the dialog.
// Not stopImmediatePropagation in capture: Tabbit's Chrome 157 calls at-target listeners in registration order.
// Tests of the #546 guard itself must handle the dialog explicitly instead.
const quiet = () => {
  BeforeUnloadEvent.prototype.preventDefault = function () {};
  Object.defineProperty(BeforeUnloadEvent.prototype, 'returnValue', {configurable: true, get() { return ''; }, set() {}});
  window.onbeforeunload = null;
  return true;
};
const report = [];
for (const p of pages()) {
  for (const f of p.frames()) {
    try { await f.evaluate(quiet); report.push({url: f.url().slice(0, 80), ok: true}); }
    catch (e) { report.push({url: f.url().slice(0, 80), ok: false, error: String(e).slice(0, 120)}); }
  }
}
return report;
