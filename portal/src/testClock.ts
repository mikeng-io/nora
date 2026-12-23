// Every test file opens on Thursday 24 December 2026 at 14:06 local time, and its clock runs on from
// there. The sample's people, plans and pictures go by the hour and the week, so on the real clock a
// test could pass by day and fail by night. A test that needs another moment sets its own.
const Real = Date;
const real = Real.now;
const shift = new Real(2026, 11, 24, 14, 6).getTime() - real();
const now = () => real() + shift;

Real.now = now;
globalThis.Date = new Proxy(Real, {
  construct: (target, given, as) => Reflect.construct(target, given.length ? given : [now()], as),
  apply: () => new Real(now()).toString(),
});
